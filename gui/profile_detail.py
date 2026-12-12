"""Profile detail (Figma: "Profile Detail & Export/Import"): posts with comments, export and import."""
import os
import webbrowser
from datetime import datetime

from fastapi.responses import RedirectResponse
from nicegui import run, ui

from gui import service
from gui.layout import (C, alert, badge, btn, confirm_scrape_without_login, label_caps, page_frame,
                        platform_tag, profile_href)

EXPORT_FORMATS = {"1": "Excel .xlsx (3 sheets) + CSV", "2": "Word .docx (comments under each post)", "3": "PDF .pdf"}
EXTENSIONS = {"1": "xlsx", "2": "docx", "3": "pdf"}
POSTS_PAGE = 20
COMMENTS_SHOWN = 4
COMMENTS_TABLE_MAX = 500


@ui.page("/report", title="Instaparser · Word report")
def report_page():
    """'Word Reports' in the sidebar: the export panel of the current profile."""
    cur = service.STATE.get("current")
    if not cur:
        return RedirectResponse("/profiles")
    return RedirectResponse(profile_href(cur["platform"], cur["username"]))


@ui.page("/profile/{platform}/{username}", title="Instaparser · Profile")
def profile_detail_page(platform: str, username: str):
    with page_frame("Profiles"):
        ProfileDetailView(platform, username)


class ProfileDetailView:
    def __init__(self, platform: str, username: str):
        self.platform, self.username = platform, username
        self.data = None
        self.loaded = False
        self.limit = POSTS_PAGE
        self.expanded: set[str] = set()
        self.import_file: tuple[str, bytes] | None = None
        self.comment_query = ""
        self.syncing = False
        self.body()
        ui.timer(0.05, self.load, once=True)
        ui.timer(2.0, self.watch_sync)

    async def load(self):
        self.data = await run.io_bound(service.profile_full, self.platform, self.username)
        self.loaded = True
        if self.data:
            service.set_current(self.platform, self.data["username"])
        self.body.refresh()

    # ------------------------------------------------------------------ page
    @ui.refreshable_method
    def body(self):
        d = self.data
        with ui.row().classes("items-center gap-1.5 text-[13px] font-bold text-[#c6aebd]"):
            ui.link("PROFILES", "/profiles").classes("text-[#c6aebd] no-underline")
            ui.label(f"/ @{self.username.upper()}")
        if not self.loaded:
            with ui.row().classes("items-center gap-2 text-[#aaa7ae]"):
                ui.spinner(size="md", color="accent")
                ui.label("Loading the profile…")
            return
        if d is None:
            ui.label(f"No data for @{self.username} yet.").classes("text-[32px] leading-10 font-bold")
            ui.label("Scrape the profile first; it shows up here when it is in the database.").classes(
                "text-[#aaa7ae]")
            btn("Go to Home", "home", "primary", lambda: ui.navigate.to("/?step=1")).classes("self-start")
            return
        self.header(d)
        with ui.tabs().props("dense no-caps align=left active-color=white indicator-color=accent "
                             "inline-label").classes("w-full text-[#aaa7ae]").style(
                f"border-bottom:1px solid {C['line']}") as tabs:
            t_both = ui.tab("both", "Posts & comments")
            ui.tab("posts", "Posts")
            ui.tab("comments", "Comments")
            ui.tab("bio", "Profile & bio")
        with ui.row().classes("w-full gap-7 no-wrap items-start"):
            with ui.tab_panels(tabs, value=t_both).props("animated=false").classes(
                    "flex-1 min-w-0 rounded bg-[#28232e]"):
                with ui.tab_panel("both").classes("p-0"):
                    self.posts_with_comments()
                with ui.tab_panel("posts").classes("p-5"):
                    self.posts_table(d)
                with ui.tab_panel("comments").classes("p-5"):
                    self.comments_table()
                with ui.tab_panel("bio").classes("p-6"):
                    self.bio(d)
            with ui.column().classes("w-[380px] shrink-0 gap-6"):
                self.export_panel(d)
                self.import_panel(d)
                self.session_alert()

    def header(self, d: dict):
        with ui.row().classes("w-full items-start justify-between no-wrap"):
            with ui.column().classes("gap-1.5 min-w-0"):
                with ui.row().classes("items-center gap-2.5 no-wrap"):
                    ui.label(f"@{d['username']}").classes("text-[32px] leading-10 font-bold truncate")
                    platform_tag(d["platform"])
                    if d["in_db"]:
                        badge(f"In DB · {d['latest']}" if d["latest"] else "In DB", "positive")
                    else:
                        badge("In memory", "warning")
                about = " · ".join(x for x in (d["full_name"], d["bio"]) if x)
                if about:
                    ui.label(about[:220]).classes("text-base text-[#aaa7ae]")
                with ui.row().classes("gap-5 text-[13px]"):
                    for value, name in ((service.compact_number(d["followers"]), "followers"),
                                        (f"{d['stored_posts']:,}", "posts in DB"), (f"{d['comments']:,}", "comments"),
                                        (f"{d['posts_count']:,}" if d["posts_count"] else "—", "total posts on profile")):
                        with ui.row().classes("gap-1.5 items-baseline"):
                            ui.label(value).classes("font-medium")
                            ui.label(name).classes("text-[#aaa7ae]")
            with ui.column().classes("items-end gap-2 shrink-0"):
                self.sync_btn = btn("Sync now", "sync", "secondary", self.sync_now)
                self.sync_note = ui.label("").classes("text-[13px] text-[#a6b7c0]")
                self.watch_sync()

    # ------------------------------------------------------------------ tab: posts & comments
    @ui.refreshable_method
    def posts_with_comments(self):
        d = self.data
        posts = d["posts"]
        with ui.column().classes("w-full gap-0 px-6 pb-4"):
            with ui.row().classes("w-full items-center justify-between py-4"):
                ui.label(f"{len(posts):,} posts, newest first").classes("text-[13px] text-[#aaa7ae]")
                with ui.row().classes("gap-2"):
                    badge("By date", "neutral")
                    if d["has_photos"]:
                        badge("With photos", "neutral")
            if not posts:
                ui.label("No posts saved for this profile yet.").classes("py-6 text-[#aaa7ae]")
            for i, p in enumerate(posts[:self.limit], 1):
                self.post_block(i, p, d["platform"])
            if len(posts) > self.limit:
                btn(f"Show more posts ({len(posts) - self.limit:,} left)", "expand_more", "ghost",
                    self.more_posts).classes("self-center mt-3")

    def more_posts(self):
        self.limit += POSTS_PAGE
        self.posts_with_comments.refresh()

    def post_block(self, i: int, p: dict, platform: str):
        with ui.column().classes("w-full gap-2 py-5").style(f"border-top:1px solid {C['line']}" if i > 1 else ""):
            with ui.row().classes("w-full items-center gap-3 no-wrap"):
                ui.label(f"POST #{i}").classes("text-[13px] font-bold text-[#c6aebd]")
                link = ui.label(p["shortcode"]).classes("text-[13px] text-[#aaa7ae]")
                if p["url"]:
                    link.classes("cursor-pointer hover:underline").on("click", lambda u=p["url"]: webbrowser.open(u))
                ui.space()
                ui.label(p["date"]).classes("text-[13px] text-[#aaa7ae]")
            if p["caption"]:
                ui.label(p["caption"]).classes("text-base line-clamp-3")
            site = "Threads" if platform == "threads" else "Instagram"
            with ui.row().classes("gap-4 text-[13px]"):
                for value, name in ((p["likes"], "likes"), (p["comments_count"], f"comments on {site}"),
                                    (len(p["comments"]), "collected")):
                    with ui.row().classes("gap-1.5"):
                        ui.label(f"{value:,}")
                        ui.label(name).classes("text-[#aaa7ae]")
            comments = p["comments"]
            if not comments:
                ui.label(f"No comments found, or {site} hid them").classes("text-[13px] text-[#aaa7ae]")
                return
            open_all = p["shortcode"] in self.expanded
            shown = comments if open_all else comments[:COMMENTS_SHOWN]
            with ui.column().classes("w-full gap-2 pt-1"):
                for c in shown[:300]:
                    with ui.row().classes("w-full gap-2.5 no-wrap items-start"):
                        ui.label(f"@{c['author']}").classes("shrink-0 text-base font-medium")
                        ui.label(c["text"]).classes("text-base")
                if open_all and len(comments) > 300:
                    ui.label(f"… {len(comments) - 300:,} more in the Comments tab").classes("text-[13px] text-[#aaa7ae]")
            if len(comments) > COMMENTS_SHOWN:
                label = "Show fewer comments" if open_all else f"Show {len(comments) - COMMENTS_SHOWN:,} more comments"
                with ui.row().classes("items-center gap-1.5 cursor-pointer text-[#a6b7c0]").on(
                        "click", lambda sc=p["shortcode"]: self.toggle(sc)):
                    ui.label(label).classes("text-base font-medium")
                    ui.icon("expand_less" if open_all else "expand_more", size="18px")

    def toggle(self, shortcode: str):
        self.expanded ^= {shortcode}
        self.posts_with_comments.refresh()

    # ------------------------------------------------------------------ tabs: posts, comments, bio
    def posts_table(self, d: dict):
        columns = [
            {"name": "date", "label": "Date", "field": "date", "sortable": True, "align": "left"},
            {"name": "shortcode", "label": "Post code", "field": "shortcode", "align": "left"},
            {"name": "caption", "label": "Caption", "field": "caption", "align": "left",
             "style": "max-width: 380px; white-space: normal"},
            {"name": "likes", "label": "Likes", "field": "likes", "sortable": True},
            {"name": "comments_count", "label": "Comments", "field": "comments_count", "sortable": True},
            {"name": "collected", "label": "Collected", "field": "collected", "sortable": True},
        ]
        rows = [{"date": p["date"], "shortcode": p["shortcode"], "caption": (p["caption"] or "")[:160],
                 "likes": p["likes"], "comments_count": p["comments_count"], "collected": len(p["comments"])}
                for p in d["posts"]]
        ui.table(columns=columns, rows=rows, row_key="shortcode", pagination=15).props(
            "flat dark dense separator=horizontal").classes("w-full bg-transparent")

    @ui.refreshable_method
    def comments_table(self):
        q = self.comment_query.strip().lower()
        rows = []
        for p in self.data["posts"]:
            for c in p["comments"]:
                if not q or q in c["text"].lower() or q in c["author"].lower():
                    rows.append({"author": f"@{c['author']}", "text": c["text"], "shortcode": p["shortcode"]})
        total = len(rows)
        search = ui.input(placeholder="Filter by author or text", value=self.comment_query).props(
            "outlined dense dark clearable color=accent debounce=400").classes("w-full")
        with search.add_slot("prepend"):
            ui.icon("search", size="18px")
        search.on_value_change(self.filter_comments)
        ui.label(f"{total:,} comments" + (f" · showing the first {COMMENTS_TABLE_MAX}" if total > COMMENTS_TABLE_MAX
                                          else "")).classes("text-[13px] text-[#aaa7ae]")
        rows = [{**r, "id": i} for i, r in enumerate(rows[:COMMENTS_TABLE_MAX])]
        ui.table(columns=[
            {"name": "author", "label": "Author", "field": "author", "align": "left", "sortable": True},
            {"name": "text", "label": "Comment", "field": "text", "align": "left",
             "style": "max-width: 460px; white-space: normal"},
            {"name": "shortcode", "label": "Post code", "field": "shortcode", "align": "left"},
        ], rows=rows, row_key="id", pagination=20).props("flat dark dense separator=horizontal").classes(
            "w-full bg-transparent")

    def filter_comments(self, e):
        self.comment_query = e.value or ""
        self.comments_table.refresh()

    def bio(self, d: dict):
        rows = [("Username", f"@{d['username']}"), ("Platform", "Threads" if d["platform"] == "threads" else "Instagram"),
                ("Full name", d["full_name"] or "—"), ("Followers", f"{d['followers']:,}"),
                ("Posts on profile", f"{d['posts_count']:,}" if d["posts_count"] else "—"),
                ("Posts in DB", f"{d['stored_posts']:,}"), ("Comments in DB", f"{d['comments']:,}"),
                ("Unique comment authors", f"{d['authors']:,}"),
                ("Last collected here", datetime.fromisoformat(d["last_collected"]).strftime("%b %d, %Y %H:%M")
                 if d["last_collected"] else "— (console app or earlier)")]
        with ui.column().classes("w-full gap-3"):
            for k, v in rows:
                with ui.row().classes("w-full gap-4 no-wrap"):
                    ui.label(k).classes("w-56 shrink-0 text-[#aaa7ae]")
                    ui.label(v)
            label_caps("Bio")
            ui.label(d["bio"] or "—").classes("whitespace-pre-line")
            btn(f"Open on {'Threads' if d['platform'] == 'threads' else 'Instagram'}", "open_in_new", "ghost",
                lambda: webbrowser.open(d["profile_url"])).classes("self-start")

    # ------------------------------------------------------------------ side: export, import, session
    def export_panel(self, d: dict):
        with ui.column().classes("w-full gap-3"):
            ui.label("Export").classes("text-[22px] font-semibold")
            fmt = ui.radio(EXPORT_FORMATS, value="2").props("color=accent")
            folder = ui.input("Folder", value=service.STATE.get("export_folder") or service.EXPORT_DIR).props(
                "outlined dark color=accent").classes("w-full")
            with folder.add_slot("prepend"):
                ui.icon("folder_open", size="18px")
            label_caps("File name")
            name = ui.label("").classes("text-[13px]")

            def preview():
                ext = EXTENSIONS[fmt.value]
                stem = f"{d['username']}_{datetime.now():%Y-%m-%d_%H-%M-%S}"
                name.set_text(f"{stem}.xlsx + .csv" if ext == "xlsx" else f"{stem}.{ext}")

            preview()
            fmt.on_value_change(preview)
            ui.label("Post photos are included in Word if they were downloaded during scraping.").classes(
                "text-[13px] text-[#aaa7ae]")

            async def export():
                target = (folder.value or "").strip() or service.EXPORT_DIR
                service.STATE["export_folder"] = target
                service.save_state()
                button.props("loading")
                try:
                    files = await run.io_bound(service.export_report, d["platform"], d["username"], fmt.value, target)
                except Exception as e:
                    ui.notify(f"Export failed: {e}", type="negative", multi_line=True)
                    return
                finally:
                    button.props(remove="loading")
                preview()
                if not files:
                    ui.notify("Nothing was exported.", type="warning")
                    return
                ui.notify(f"Saved {len(files)} file(s) to {os.path.dirname(os.path.abspath(files[0]))}",
                          type="positive", multi_line=True)
                saved.clear()
                with saved:
                    for path in files:
                        with ui.row().classes("w-full items-center gap-2 cursor-pointer text-[13px] text-[#a6b7c0] "
                                              "no-wrap").on("click", lambda p=path: service.open_path(p)):
                            ui.icon("description", size="16px")
                            ui.label(os.path.basename(path)).classes("truncate hover:underline")

            button = btn("Export", "download", "primary", export).classes("w-full")
            saved = ui.column().classes("w-full gap-1")

    def import_panel(self, d: dict):
        with ui.column().classes("w-full gap-3"):
            ui.label("Import comments").classes("text-[22px] font-semibold")
            ui.label("Import from .csv, .xlsx, or .json without signing in. Encoding is detected automatically.").classes(
                "text-[13px] text-[#aaa7ae]")
            chosen = ui.label("").classes("text-[13px] text-[#a6b7c0]")
            chosen.set_visibility(False)

            async def picked(e):
                self.import_file = (e.file.name, await e.file.read())
                chosen.set_text(f"Selected: {e.file.name}")
                chosen.set_visibility(True)

            ui.upload(label="Drop a file here or click to browse", auto_upload=True, on_upload=picked,
                      max_files=1).props('accept=".csv,.xlsx,.xls,.json" flat bordered hide-upload-btn '
                                         'color=transparent text-color=grey-5').classes(
                "w-full").style(f"border:1px dashed {C['line']}; background:{C['void']}")
            first = d["posts"][0]["shortcode"] if d["posts"] else ""
            code = ui.input("Post code (used when the file has no post column)", value=first).props(
                "outlined dark color=accent").classes("w-full")
            with code.add_slot("prepend"):
                ui.icon("link", size="18px")

            async def do_import():
                if not self.import_file:
                    ui.notify("Choose a file first.", type="warning")
                    return
                name, data = self.import_file
                try:
                    count = await run.io_bound(service.import_comments, d["platform"], d["username"], name, data,
                                               code.value or first)
                except Exception as e:
                    ui.notify(f"Import failed: {e}", type="negative", multi_line=True)
                    return
                ui.notify(f"Imported {count:,} comments.", type="positive")
                self.import_file = None
                await self.load()

            btn("Import", "upload", "secondary", do_import).classes("w-full")

    def session_alert(self):
        auth = service.auth_status()
        if self.platform == "threads":
            if auth["threads"]["logged_in"]:
                alert("Session active", "Threads login is saved in the browser profile: full posts and reply threads "
                      "are collected.", "info", "verified_user")
            else:
                alert("Not signed in to Threads", "Only a few recent posts load without replies. Sign in from the "
                      "account card at the bottom left.", "warning", "warning")
        elif auth["instagram"]["logged_in"]:
            who = f"@{auth['instagram']['username']}" if auth["instagram"].get("username") else "your account"
            alert("Session active", f"Cookies for {who} connected. Comments from public posts are fetched via REST API.",
                  "info", "verified_user")
        else:
            alert("Not signed in to Instagram", "Some comments may be hidden and limits trigger sooner. Sign in from "
                  "the account card at the bottom left.", "warning", "warning")

    # ------------------------------------------------------------------ sync
    async def sync_now(self):
        acc = {"platform": self.platform, "username": self.data["username"] if self.data else self.username}
        if not await confirm_scrape_without_login([acc]):
            return
        try:
            service.start_scrape([acc], service.STATE["options"])
        except RuntimeError as e:
            ui.notify(str(e), type="warning")
            return
        self.syncing = True
        ui.notify(f"Syncing @{acc['username']}… The log is on the Home page.", type="info")
        self.watch_sync()

    def watch_sync(self):
        if not hasattr(self, "sync_btn") or self.sync_btn.is_deleted:
            return
        live = service.job_account_state(self.platform, self.username)
        job = service.JOB
        if live and live["state"] == "running":
            self.sync_btn.set_enabled(False)
            self.sync_note.set_text(f"syncing · post {job.current} of {job.total}" if job.total else "syncing…")
            self.syncing = True
        elif live:
            self.sync_btn.set_enabled(False)
            self.sync_note.set_text("queued in the current scrape")
            self.syncing = True
        else:
            self.sync_btn.set_enabled(not (job and job.active))
            self.sync_note.set_text("")
            if self.syncing:  # just finished: reload what was collected
                self.syncing = False
                ui.timer(0.1, self.load, once=True)
