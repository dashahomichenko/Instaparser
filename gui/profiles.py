"""Profiles directory (Figma: "Profiles Directory & Side Drawer"): searchable table and profile drawer."""
import webbrowser
from datetime import datetime

from nicegui import run, ui

from gui import service
from gui.layout import C, badge, btn, confirm_scrape_without_login, page_frame, platform_tag, profile_href

PAGE_SIZE = 10
FILTERS = {"all": "All", "instagram": "Instagram", "threads": "Threads", "update": "Needs update"}
SORTS = {"username": "Username", "posts": "Most posts", "comments": "Most comments", "last_post": "Newest post"}


@ui.page("/profiles", title="Instaparser · Profiles")
def profiles_page(open: str = ""):  # noqa: A002 - query parameter name
    with page_frame("Profiles"):
        ProfilesView(open)


class ProfilesView:
    def __init__(self, open_key: str):
        self.rows: list[dict] = []
        self.loaded = False
        self.search = ""
        self.filter = "all"
        self.sort = "username"
        self.page = 1
        self.selected: dict | None = None
        self.detail = None
        self.analysis = None
        self.open_key = open_key
        self.job_was_active = False

        self.build_header()
        self.build_toolbar()
        with ui.row().classes("w-full gap-6 no-wrap items-start"):
            with ui.column().classes("flex-1 min-w-0 rounded bg-[#28232e] gap-0"):
                self.table()
            self.drawer_box = ui.column().classes("w-[400px] shrink-0 gap-5")
            with self.drawer_box:
                self.drawer()
        ui.timer(0.05, self.load, once=True)
        ui.timer(2.0, self.tick)

    # ------------------------------------------------------------------ header + toolbar
    def build_header(self):
        with ui.row().classes("w-full items-end justify-between no-wrap"):
            with ui.column().classes("gap-1.5"):
                ui.label("PROFILES · INSTAGRAM + THREADS").classes("text-[13px] font-bold text-[#c6aebd]")
                ui.label("Profiles").classes("text-[32px] leading-10 font-bold")
                self.subtitle = ui.label("Loading…").classes("text-base text-[#aaa7ae]")
            with ui.row().classes("gap-3 no-wrap"):
                upload = ui.upload(auto_upload=True, on_upload=self.import_txt).props('accept=".txt"').classes("hidden")
                btn("Import .txt", "upload_file", "secondary", lambda: upload.run_method("pickFiles"))
                btn("Add profile", "person_add", "primary", lambda: ui.navigate.to("/?step=1"))

    def build_toolbar(self):
        with ui.row().classes("w-full items-center gap-3 no-wrap"):
            search = ui.input(placeholder="Search by username or name").props(
                "outlined dense dark clearable color=accent").classes("flex-1")
            with search.add_slot("prepend"):
                ui.icon("search", size="18px")
            search.on_value_change(self.on_search)
            with ui.row().classes("gap-3 no-wrap"):
                self.filter_chips()
            with ui.button("Filters", icon="filter_list").props("flat no-caps").classes("text-[#d5d3d6] font-semibold"):
                with ui.menu():
                    for key, name in SORTS.items():
                        ui.menu_item(f"Sort: {name}", on_click=lambda k=key: self.set_sort(k))

    @ui.refreshable_method
    def filter_chips(self):
        counts = {"all": len(self.rows),
                  "instagram": sum(r["platform"] == "instagram" for r in self.rows),
                  "threads": sum(r["platform"] == "threads" for r in self.rows),
                  "update": sum(r["status"] == "UPDATE" for r in self.rows)}
        for key, name in FILTERS.items():
            active = key == self.filter
            with ui.row().classes("items-center gap-1.5 px-2.5 py-1.5 cursor-pointer no-wrap").style(
                    f"background:{C['magenta'] if active else C['mag_dkr']}").on("click", lambda k=key: self.set_filter(k)):
                ui.label(name).classes("text-[13px]").style(f"color:{C['on_brand'] if active else C['blush']}")
                ui.label(str(counts[key])).classes("text-[11px] font-bold").style(
                    f"color:{C['blush'] if active else C['dim']}")

    # ------------------------------------------------------------------ data
    async def load(self):
        self.rows = await run.io_bound(service.list_profiles, "")
        self.loaded = True
        online = await run.io_bound(service.database.is_postgres_available)
        scraping = sum(1 for a in (service.JOB.accounts if service.JOB and service.JOB.active else [])
                       if a["state"] in ("running", "queued"))
        updates = sum(r["status"] == "UPDATE" for r in self.rows)
        where = "in database" if online else "from this session (PostgreSQL offline)"
        self.subtitle.set_text(f"{len(self.rows)} profiles {where} · {scraping} scraping now · "
                               f"{updates} ready to update")
        self.filter_chips.refresh()
        self.table.refresh()
        if self.open_key and ":" in self.open_key:
            platform, username = self.open_key.split(":", 1)
            self.open_key = ""
            await self.select({"platform": platform, "username": username})

    def visible_rows(self) -> list[dict]:
        rows = self.rows
        q = self.search.strip().lower().lstrip("@")
        if q:
            rows = [r for r in rows if q in r["username"].lower() or q in (r["full_name"] or "").lower()]
        if self.filter in ("instagram", "threads"):
            rows = [r for r in rows if r["platform"] == self.filter]
        elif self.filter == "update":
            rows = [r for r in rows if r["status"] == "UPDATE"]
        key = {"username": lambda r: r["username"].lower(), "posts": lambda r: -r["stored_posts"],
               "comments": lambda r: -r["stored_comments"],
               "last_post": lambda r: -(datetime.fromisoformat(r["latest_post_date"]).timestamp()
                                        if r.get("latest_post_date") else 0)}[self.sort]
        return sorted(rows, key=key)

    def on_search(self, e):
        self.search = e.value or ""
        self.page = 1
        self.table.refresh()

    def set_filter(self, key: str):
        self.filter, self.page = key, 1
        self.filter_chips.refresh()
        self.table.refresh()

    def set_sort(self, key: str):
        self.sort, self.page = key, 1
        self.table.refresh()

    def set_page(self, page: int):
        self.page = page
        self.table.refresh()

    async def tick(self):
        job = service.JOB
        if job and (job.active or self.job_was_active):
            self.job_was_active = job.active
            await self.load()
            if self.selected:
                self.drawer.refresh()

    # ------------------------------------------------------------------ table
    @ui.refreshable_method
    def table(self):
        rows = self.visible_rows()
        pages = max(1, (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE)
        self.page = min(self.page, pages)
        shown = rows[(self.page - 1) * PAGE_SIZE: self.page * PAGE_SIZE]

        head = "text-xs font-bold uppercase text-[#aaa7ae]"
        with ui.row().classes("w-full items-center gap-2.5 px-5 py-3.5 no-wrap").style(
                f"border-bottom:1px solid {C['line']}"):
            ui.label("Profile").classes(f"flex-1 {head}")
            for name, width in (("Platform", 80), ("Posts", 64), ("Comments", 84), ("Last post", 100), ("Status", 112)):
                ui.label(name).classes(f"{head} shrink-0").style(f"width:{width}px")
        if not self.loaded:
            with ui.row().classes("items-center gap-2 px-5 py-8 text-[#aaa7ae]"):
                ui.spinner(size="sm", color="accent")
                ui.label("Loading profiles from the database…")
        elif not shown:
            ui.label("No profiles yet. Add usernames on the Home page and start scraping."
                     if not self.rows else "Nothing matches the search.").classes("px-5 py-8 text-[#aaa7ae]")
        for r in shown:
            selected = bool(self.selected and self.selected["key"] == r["key"])
            row = ui.row().classes("w-full items-center gap-2.5 px-5 py-3 no-wrap cursor-pointer").style(
                f"border-bottom:1px solid {C['line']}").on("click", lambda r=r: self.select(r))
            if selected:
                row.classes("bg-[#302a37]").style(f"box-shadow: inset 2px 0 0 {C['magenta']}")
            else:
                row.classes("hover:bg-[#2d2833]")
            with row:
                with ui.column().classes("flex-1 gap-0 min-w-0"):
                    ui.label(f"@{r['username']}").classes("w-full text-base font-medium truncate")
                    ui.label(r["full_name"] or "—").classes("w-full text-[13px] text-[#aaa7ae] truncate")
                with ui.element("div").classes("flex shrink-0").style("width:80px"):
                    platform_tag(r["platform"])
                ui.label(f"{r['stored_posts']:,}" if r["stored_posts"] else "—").classes("text-[13px] shrink-0").style("width:64px")
                ui.label(f"{r['stored_comments']:,}" if r["stored_comments"] else "—").classes("text-[13px] shrink-0").style(
                    "width:84px")
                ui.label(r["last_post"]).classes("text-[13px] shrink-0").style("width:100px")
                with ui.element("div").classes("flex shrink-0").style("width:112px"):
                    badge(r["status"], r["status_tone"])
        with ui.row().classes("w-full items-center justify-between px-5 py-3.5"):
            first = (self.page - 1) * PAGE_SIZE + 1 if rows else 0
            ui.label(f"{first}–{min(self.page * PAGE_SIZE, len(rows))} of {len(rows)}").classes(
                "text-[13px] text-[#aaa7ae]")
            if pages > 1:
                ui.pagination(1, pages, direction_links=True, value=self.page,
                              on_change=lambda e: self.set_page(e.value)).props(
                    "max-pages=5 boundary-numbers unelevated color=dark active-color=accent text-color=grey-4 "
                    "active-text-color=white gutter=6px square")

    # ------------------------------------------------------------------ drawer
    async def select(self, row: dict):
        platform, username = row["platform"], row["username"]
        self.selected = {"key": service.key_of(platform, username), "platform": platform, "username": username}
        self.detail, self.analysis = None, None
        self.table.refresh()
        self.drawer.refresh()
        self.detail = await run.io_bound(service.profile_detail, platform, username)
        self.drawer.refresh()
        if self.detail:
            service.set_current(platform, username)
            self.analysis = await run.io_bound(service.profile_analytics, platform, username)
            if self.selected and self.selected["key"] == service.key_of(platform, username):
                self.drawer.refresh()

    def close_drawer(self):
        self.selected = self.detail = self.analysis = None
        self.table.refresh()
        self.drawer.refresh()

    @ui.refreshable_method
    def drawer(self):
        self.drawer_box.set_visibility(self.selected is not None)
        if not self.selected:
            return
        d = self.detail
        with ui.row().classes("w-full items-center justify-between"):
            ui.label("PROFILE").classes("text-xs font-bold text-[#aaa7ae]")
            ui.button(icon="close", on_click=self.close_drawer).props("flat dense round").classes("text-[#d5d3d6]")
        if d is None:
            ui.spinner(size="lg", color="accent")
            return

        with ui.column().classes("w-full gap-1"):
            with ui.row().classes("items-center gap-2"):
                ui.label(f"@{d['username']}").classes("text-[22px] leading-[30px] font-semibold")
                platform_tag(d["platform"])
            if d["full_name"]:
                ui.label(d["full_name"]).classes("text-base font-medium")
            if d["bio"]:
                ui.label(d["bio"][:220]).classes("text-[13px] text-[#aaa7ae]")

        self.status_box(d)

        with ui.grid(columns=2).classes("w-full gap-2"):
            for value, name in ((service.compact_number(d["followers"]), "Followers"),
                                (f"{d['stored_posts']:,}" + (f" / {d['posts_count']:,}" if d["posts_count"] else ""),
                                 "Posts collected"),
                                (f"{d['comments']:,}", "Comments"), (f"{d['authors']:,}", "Unique authors")):
                with ui.column().classes("gap-0.5 px-3.5 py-3 bg-[#302a37]"):
                    ui.label(value).classes("text-2xl leading-10 font-medium")
                    ui.label(name).classes("text-[13px] text-[#aaa7ae]")

        a = self.analysis
        if a is None:
            with ui.row().classes("items-center gap-2 text-[13px] text-[#aaa7ae]"):
                ui.spinner(size="sm", color="accent")
                ui.label("Analysing comments…")
        else:
            self.month_chart(a["months"])
            self.lemmas(a["lemmas"])
            self.languages(a["languages"])

        if d["recent_posts"]:
            with ui.column().classes("w-full gap-2"):
                ui.label("RECENT POSTS").classes("text-xs font-bold text-[#aaa7ae]")
                for p in d["recent_posts"]:
                    with ui.row().classes("w-full items-center gap-3 p-2 bg-[#302a37] no-wrap cursor-pointer text-[13px]"
                                          ).on("click", lambda u=p["url"]: u and webbrowser.open(u)):
                        ui.label(p["caption"]).classes("flex-1 truncate")
                        ui.label(f"{p['comments']:,}").classes("text-[#aaa7ae]")

        with ui.row().classes("w-full gap-2.5 no-wrap"):
            btn("Analyze", "title", "primary",
                lambda: ui.navigate.to(f"/analysis?p={d['platform']}:{d['username']}")).classes("flex-1")
            fetch = btn("Fetch new", "refresh", "secondary", lambda: self.fetch_new(d)).classes("flex-1")
            if d.get("sample"):
                fetch.disable()
        btn("Full profile & export", "article", "secondary",
            lambda: ui.navigate.to(profile_href(d["platform"], d["username"]))).classes("w-full")
        with ui.row().classes("w-full justify-between"):
            site = "Threads" if d["platform"] == "threads" else "Instagram"
            if not d.get("sample"):  # the sample is made up: there is no real page to open
                btn(f"Open on {site}", "open_in_new", "ghost", lambda: webbrowser.open(d["profile_url"]))
            btn("Delete", "delete_outline", "ghost", lambda: self.confirm_delete(d))

    def status_box(self, d: dict):
        live = service.job_account_state(d["platform"], d["username"])
        job = service.JOB
        with ui.column().classes("w-full gap-2 p-3 rounded").style(
                f"background:{C['void']}; border:1px solid {C['line']}"):
            if live and live["state"] == "running":
                badge("Active", "info")
                eta = job.eta_seconds()
                ui.label(f"Scraping · post {job.current} of {job.total or '?'}"
                         + (f" · ~{service.clock(eta)} left" if eta is not None else "")).classes(
                    "text-[13px] text-[#a6b7c0]")
                ui.linear_progress(job.current / job.total if job.total else 0, show_value=False, size="20px",
                                   color="accent").props("square track-color=dark")
            elif live:
                badge("Queued", "info")
                ui.label("Waiting in the queue.").classes("text-[13px] text-[#a6b7c0]")
            else:
                badge(d["status"], d["status_tone"])
                when = datetime.fromisoformat(d["last_collected"]).strftime("%b %d, %H:%M") \
                    if d["last_collected"] else None
                text = "Made up, kept in memory only" if d.get("sample") else \
                    f"Last collected {when}" if when else "Collected earlier"
                if d["run_time"]:
                    text += f" · took {service.clock(d['run_time'])}"
                ui.label(text).classes("text-[13px] text-[#aaa7ae]")

    def month_chart(self, months: dict):
        bars = months["bars"]
        if not bars:
            return
        with ui.column().classes("w-full gap-2.5"):
            with ui.row().classes("w-full justify-between"):
                ui.label("COMMENTS BY MONTH").classes("text-xs font-bold text-[#aaa7ae]")
                if months["change"] is not None:
                    up = months["change"] >= 0
                    ui.label(f"{'+' if up else ''}{months['change']}%").classes("text-[13px]").style(
                        f"color:{'#aabdac' if up else '#ff7d8c'}")
            top = max(b["count"] for b in bars) or 1
            with ui.row().classes("w-full items-end gap-1.5 no-wrap").style("height:64px"):
                for i, b in enumerate(bars):
                    last = i == len(bars) - 1
                    with ui.element("div").classes("flex-1").style(
                            f"height:{max(2, round(62 * b['count'] / top))}px; "
                            f"background:{C['magenta'] if last else C['teal']}; opacity:{1 if last else 0.75}"):
                        ui.tooltip(f"{b['month']}: {b['count']:,} comments")
            with ui.row().classes("w-full justify-between text-xs font-bold uppercase text-[#aaa7ae]"):
                for i in (0, 3, 6, 9, len(bars) - 1):
                    if i < len(bars):
                        ui.label(bars[i]["label"])

    def lemmas(self, lemmas: list[dict]):
        if not lemmas:
            return
        with ui.column().classes("w-full gap-2.5"):
            ui.label("TOP LEMMAS").classes("text-xs font-bold text-[#aaa7ae]")
            with ui.row().classes("w-full gap-2"):
                for i, item in enumerate(lemmas):
                    with ui.row().classes("items-center gap-1.5 px-2.5 py-1.5 no-wrap").style(
                            f"background:{C['magenta'] if i == 0 else C['mag_dkr']}"):
                        ui.label(item["lemma"]).classes("text-[13px]").style(
                            f"color:{C['on_brand'] if i == 0 else C['blush']}")
                        ui.label(str(item["count"])).classes("text-[11px] font-bold").style(
                            f"color:{C['blush'] if i == 0 else C['dim']}")

    def languages(self, langs: list[dict]):
        if not langs:
            return
        colors = [C["magenta"], C["blush"], C["teal"], C["dim"]]
        shown = langs[:4]
        with ui.column().classes("w-full gap-2"):
            ui.label("COMMENT LANGUAGES").classes("text-xs font-bold text-[#aaa7ae]")
            with ui.row().classes("w-full gap-0.5 no-wrap").style("height:10px"):
                for i, lang in enumerate(shown):
                    ui.element("div").style(f"flex:{max(lang['percent'], 1)} 0 0; height:10px; background:{colors[i]}")
            with ui.row().classes("gap-4"):
                for i, lang in enumerate(shown):
                    with ui.row().classes("items-center gap-1.5"):
                        ui.element("div").style(f"width:8px; height:8px; background:{colors[i]}")
                        ui.label(f"{lang['lang']} {lang['percent']}%").classes("text-[13px]")

    # ------------------------------------------------------------------ actions
    async def fetch_new(self, d: dict):
        if not await confirm_scrape_without_login([d]):
            return
        try:
            service.start_scrape([{"platform": d["platform"], "username": d["username"]}], service.STATE["options"])
        except RuntimeError as e:
            ui.notify(str(e), type="warning")
            return
        self.job_was_active = True
        ui.notify(f"Updating @{d['username']}…", type="info")
        self.drawer.refresh()

    async def confirm_delete(self, d: dict):
        with ui.dialog() as dialog, ui.card().classes("bg-[#28232e] gap-4"):
            ui.label(f"Delete @{d['username']}?").classes("text-lg font-semibold")
            ui.label(f"This removes the profile, its {d['stored_posts']:,} posts and {d['comments']:,} comments "
                     "from the database. It cannot be undone.").classes("text-[13px] text-[#aaa7ae] max-w-[360px]")
            with ui.row().classes("w-full justify-end gap-2"):
                btn("Cancel", None, "ghost", dialog.close)
                btn("Delete", "delete_outline", "danger", lambda: dialog.submit(True))

        if not await dialog:
            return
        ok, msg = await run.io_bound(service.delete_profile, d["platform"], d["username"])
        ui.notify(msg, type="positive" if ok else "negative")
        if ok:
            self.close_drawer()
            await self.load()

    async def import_txt(self, e):
        text = await e.file.text("utf-8-sig")
        accounts = service.parse_accounts(text, service.STATE["platform"])
        if not accounts:
            ui.notify("No usernames found in the file.", type="warning")
            return
        queue = service.STATE.get("queue") or []
        known = {service.key_of(a["platform"], a["username"]) for a in queue}
        queue += [a for a in accounts if service.key_of(a["platform"], a["username"]) not in known]
        service.STATE["queue"] = queue
        service.save_state()
        ui.navigate.to("/?step=1")
