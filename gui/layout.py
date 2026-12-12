"""Shared look and building blocks: palette, sidebar, badges, platform tags, section frame."""
from contextlib import contextmanager

from nicegui import app, background_tasks, run, ui

from gui import service

# Palette from the Figma UI kit (dark)
C = {
    "void": "#201c25", "s1": "#28232e", "s2": "#302a37", "s3": "#332d3b", "line": "#49404f",
    "magenta": "#795d73", "blush": "#c6aebd", "mauve": "#d5d3d6", "dim": "#aaa7ae", "on_brand": "#f1edf0",
    "mag_dkr": "#4c3b48", "teal": "#a6b7c0",
}
# Badge tones: (background, border, text)
TONES = {
    "positive": ("#29322d", "#4a594e", "#aabdac"),
    "warning": ("#2a1d02", "#5c4206", "#f5cd6b"),
    "negative": ("#280003", "#6b1420", "#ff7d8c"),
    "info": ("#262b30", "#465159", "#a6b7c0"),
    "neutral": ("#302a37", "#49404f", "#d5d3d6"),
}

NAV = [
    ("MAIN", [("Home", "home", "/"), ("Profiles", "person", "/profiles")]),
    ("COLLECT", [("Batch Mode", "link", "/batch"), ("Scraping", "play_arrow", "/?step=2")]),
    ("ANALYSIS", [("Text Analysis", "title", "/analysis"), ("BM25 Search", "search", "/search"),
                  ("Mention Graph", "hub", None), ("Giveaway", "redeem", "/?step=3")]),
    ("EXPORT", [("Word Reports", "download", "/report"), ("Database", "storage", None)]),
]


def setup_theme():
    app.colors(primary="#884879", secondary="#362b40", accent=C["magenta"], dark=C["s1"], dark_page=C["void"],
               positive="#aabdac", negative="#ff7d8c", warning="#f5cd6b", info=C["teal"])


def coming_soon(what: str = "This page"):
    ui.notify(f"{what} is coming in a future update.", type="info", position="top")


def label_caps(text: str, size: str = "text-[13px]"):
    return ui.label(text).classes(f"{size} font-bold uppercase tracking-wide text-[#aaa7ae]")


def badge(text: str, tone: str = "neutral"):
    bg, line, fg = TONES.get(tone, TONES["neutral"])
    with ui.row().classes("items-center gap-1.5 px-2.5 py-1.5 rounded no-wrap shrink-0").style(
            f"background:{bg}; border:1px solid {line}") as b:
        ui.element("div").style(f"width:6px; height:6px; background:{fg}")
        ui.label(text).classes("text-[11px] font-bold uppercase leading-none").style(f"color:{fg}")
    return b


def platform_tag(platform: str):
    if platform == "threads":
        return ui.label("THREADS").classes("text-[11px] font-bold px-1.5 py-1 shrink-0").style(
            f"background:{C['void']}; border:2px solid {C['mauve']}; color:{C['on_brand']}")
    return ui.label("IG").classes("text-[11px] font-bold px-1.5 py-1 shrink-0").style(
        f"background:{C['magenta']}; color:{C['on_brand']}")


def panel_classes() -> str:
    return "w-full rounded bg-[#28232e]"


@contextmanager
def page_frame(active: str):
    """Sidebar + scrollable main column. Use as `with page_frame('Home'):`."""
    setup_theme()
    ui.query("body").classes("bg-[#201c25] text-[#d5d3d6]")
    sidebar(active)
    with ui.column().classes("w-full max-w-[1176px] px-8 py-8 gap-6"):
        yield


def sidebar(active: str):
    with ui.left_drawer(value=True, fixed=True).props(f"width=264 bordered :breakpoint=0").classes(
            "bg-[#28232e] px-4 pt-6 pb-5 gap-1 no-wrap").style(f"border-color:{C['line']}"):
        with ui.row().classes("items-center gap-2.5 px-2 pb-4"):
            ui.icon("grid_view", size="18px").classes("text-[#d5d3d6]")
            ui.label("instaparser").classes("text-lg font-semibold text-[#d5d3d6]")

        ui.label("PLATFORM").classes("text-[11px] font-bold tracking-[1.2px] text-[#aaa7ae] px-2 pt-1 pb-1.5 font-mono")

        def set_platform(e):
            service.STATE["platform"] = e.value
            service.save_state()
            ui.navigate.reload()

        ui.toggle({"instagram": "Instagram", "threads": "Threads"}, value=service.STATE["platform"],
                  on_change=set_platform).props(
            "spread no-caps unelevated toggle-color=accent color=dark text-color=grey-5 toggle-text-color=white"
        ).classes("w-full rounded").style(f"border:1px solid {C['line']}; background:{C['void']}")

        counts = _nav_counts()
        for section, items in NAV:
            ui.label(section).classes("text-[11px] font-bold tracking-[1.2px] text-[#aaa7ae] px-2 pt-4 pb-1.5 font-mono")
            for title, icon, target in items:
                _nav_item(title, icon, target, active == title, counts.get(title))

        ui.space()
        _sidebar_status()


def _nav_counts() -> dict:
    counts = {"Batch Mode": len(service.STATE.get("queue") or []) or None}
    if service.JOB and service.JOB.active:
        counts["Scraping"] = 1
    return counts


def _nav_item(title: str, icon: str, target: str | None, selected: bool, count=None):
    def go():
        if target:
            ui.navigate.to(target)
        else:
            coming_soon(title)

    row = ui.row().classes("w-full items-center gap-3 px-3 py-2.5 cursor-pointer no-wrap relative").on("click", go)
    if selected:
        row.classes("bg-[#302a37]").style(f"box-shadow: inset 2px 0 0 {C['magenta']}")
    else:
        row.classes("hover:bg-[#302a37]")
    with row:
        ui.icon(icon, size="18px").classes("text-[#d5d3d6]" if selected else "text-[#aaa7ae]")
        ui.label(title).classes("flex-1 text-[15px] font-medium " + ("text-[#d5d3d6]" if selected else "text-[#aaa7ae]"))
        count_label = ui.label("" if count is None else str(count)).classes("text-[11px] font-bold text-[#aaa7ae]")
        if title == "Profiles":
            async def load_count():
                ov = await run.io_bound(service.overview)
                count_label.set_text(str(ov["profiles"]))
            ui.timer(0.1, load_count, once=True)
        if not target:
            ui.tooltip("Coming soon")


def db_status(prefix: str = "PostgreSQL", classes: str = "text-[13px]"):
    """Database status line. While offline, clicking it connects the database."""
    label = ui.label(f"● {prefix} · …").classes(f"{classes} text-[#aaa7ae]")
    with label:
        tip = ui.tooltip("")
    state = {"online": None, "watching": None}

    def show(text: str, color: str):
        label.set_text(f"● {prefix} · {text}")
        label.style(f"color:{color}")

    async def refresh():
        job = service.DB_JOB
        if job and job.active:
            state["watching"] = job
            return
        online = await run.io_bound(service.database.is_postgres_available)
        state["online"] = online
        show("online" if online else "offline · connect", "#aabdac" if online else "#ff7d8c")
        tip.set_text("Database connected" if online else "Click to start the database")
        label.classes(remove="cursor-pointer underline") if online else label.classes("cursor-pointer underline")

    def connect(allow_download: bool = False):
        if state["online"] is False or allow_download:
            state["watching"] = service.start_db_connect(allow_download)
            watch()

    def ask_download():
        with label.parent_slot.parent, ui.dialog() as dialog, ui.card().classes("bg-[#28232e] gap-4 p-6 w-[460px]"):
            ui.label("Download PostgreSQL?").classes("text-lg font-semibold")
            ui.label(f"Docker was not found on this computer. Instaparser can download PostgreSQL "
                     f"(about {service.db_launcher.db_portable.SIZE_MB} MB, from Maven Central) into its "
                     f"postgres_local folder and run it from there. It starts as a new, empty database.").classes(
                "text-[13px] text-[#aaa7ae]")
            with ui.row().classes("w-full justify-end gap-2"):
                btn("Cancel", None, "ghost", dialog.close)
                btn("Download", "download", "primary", lambda: (dialog.close(), connect(True)))
        dialog.open()

    def watch():
        job = state["watching"]
        if job is None:
            if service.DB_JOB and service.DB_JOB.active:
                state["watching"] = service.DB_JOB  # started on another page
            return
        if job.active:
            state["online"] = None
            show(job.message, "#f5cd6b")
            tip.set_text("Connecting the database")
            return
        state["watching"] = None
        if job.download_needed:
            background_tasks.create(refresh(), name="db-status")
            ask_download()
        elif job.error:
            ui.notify(job.error, type="negative", multi_line=True, timeout=10000)
            background_tasks.create(refresh(), name="db-status")
        elif job.unsaved:
            ui.notify(f"Database connected, but {job.unsaved} profile(s) from this session could not be saved.",
                      type="warning")
            background_tasks.create(refresh(), name="db-status")
        else:
            ui.navigate.reload()  # the page's counts and lists were loaded while offline

    label.on("click", connect)
    ui.timer(0.1, refresh, once=True)
    ui.timer(15, refresh)
    ui.timer(1.0, watch)


def _sidebar_status():
    db_status(classes="text-[13px] font-mono")
    with ui.row().classes("w-full items-center gap-3 p-3 rounded no-wrap cursor-pointer").style(
            f"background:{C['s2']}; border:1px solid {C['line']}").on(
            "click", lambda: ui.navigate.to("/signin")):
        with ui.element("div").classes("relative shrink-0"):
            with ui.element("div").classes("flex items-center justify-center").style(
                    f"width:28px; height:28px; background:{C['magenta']}"):
                avatar = ui.label("?").classes("text-sm font-bold text-white")
            dot = ui.element("div").classes("absolute rounded-full").style(
                f"width:12px; height:12px; right:-4px; bottom:-4px; border:2px solid {C['s2']}; background:#ff7d8c")
        with ui.column().classes("gap-0 flex-1 min-w-0"):
            name = ui.label("My Profile").classes("text-[15px] font-medium text-[#d5d3d6] truncate")
            sub = ui.label("…").classes("text-[13px] text-[#aaa7ae] truncate")
        ui.icon("tune", size="18px").classes("text-[#aaa7ae]")
        ui.tooltip("Sign-in settings")

    async def refresh():
        ov = await run.io_bound(service.overview)
        ig, th = ov["ig"], ov["threads_login"]
        name.set_text(f"@{ig['username']}" if ig["username"] else "My Profile")
        avatar.set_text((ig["username"] or "?")[:1].upper())
        parts = [p for p, ok in (("IG", ig["logged_in"]), ("Threads", th)) if ok]
        sub.set_text(f"{' + '.join(parts)} · online" if parts else "anonymous · not signed in")
        dot.style(f"background:{'#aabdac' if parts else '#ff7d8c'}")

    ui.timer(0.1, refresh, once=True)
    ui.timer(15, refresh)


def btn(text: str, icon: str | None = None, kind: str = "secondary", on_click=None):
    """Buttons from the UI kit: primary, secondary, ghost, danger."""
    if kind == "primary":
        b = ui.button(text, icon=icon, on_click=on_click, color="primary")
    elif kind == "danger":
        b = ui.button(text, icon=icon, on_click=on_click, color="#280003").classes("text-[#ff7d8c]").style(
            "border:1px solid #6b1420")
    elif kind == "ghost":
        b = ui.button(text, icon=icon, on_click=on_click, color=None).props("flat").classes("text-[#d5d3d6]")
    else:
        b = ui.button(text, icon=icon, on_click=on_click, color="secondary").classes("text-[#d5d3d6]").style(
            "border:1px solid #786180")
    return b.props("no-caps unelevated").classes("px-5 py-2.5 rounded text-[15px] font-semibold")


def stat_card(title: str):
    """Returns (value_label, sub_label) of a dashboard stat card."""
    with ui.column().classes("flex-1 gap-2 px-[22px] py-5 rounded bg-[#28232e] min-w-0"):
        ui.label(title).classes("text-[11px] font-bold uppercase text-[#aaa7ae]")
        value = ui.label("—").classes("text-[36px] leading-10 font-medium text-[#d5d3d6]")
        sub = ui.label("").classes("text-xs text-[#aabdac]")
    return value, sub


def alert(title: str, text: str, tone: str = "info", icon: str = "info"):
    bg, line, fg = TONES[tone]
    with ui.row().classes("w-full gap-3 px-5 py-[18px] rounded no-wrap items-start").style(
            f"background:{bg}; border:1px solid {line}; color:{fg}"):
        ui.icon(icon, size="18px").classes("mt-1")
        with ui.column().classes("gap-0.5"):
            ui.label(title).classes("text-lg font-semibold")
            ui.label(text).classes("text-[13px] opacity-85")


def profile_href(platform: str, username: str) -> str:
    return f"/profile/{platform}/{username}"


def page_header(crumb: str, title: str, subtitle: str = ""):
    """Breadcrumb, title and subtitle of a page; returns the right-hand column for badges and buttons."""
    with ui.row().classes("w-full items-start justify-between no-wrap"):
        with ui.column().classes("gap-1.5 max-w-[560px]"):
            ui.label(crumb.upper()).classes("text-[13px] font-bold text-[#c6aebd]")
            ui.label(title).classes("text-[32px] leading-10 font-bold")
            if subtitle:
                ui.label(subtitle).classes("text-base text-[#aaa7ae]")
        right = ui.column().classes("items-end gap-2.5 shrink-0")
    return right


def panel(title: str | None = None, note: str = "", classes: str = ""):
    """Dark panel with an optional header line (title left, small note right)."""
    box = ui.column().classes(f"rounded bg-[#28232e] gap-2 px-6 py-5 {classes}")
    if title:
        with box:
            with ui.row().classes("w-full items-center justify-between no-wrap"):
                ui.label(title).classes("text-lg font-semibold")
                if note:
                    ui.label(note).classes("text-[13px] text-[#aaa7ae]")
    return box


def bar_row(index: int, label: str, count: int, top: int):
    """Ranked row with a horizontal bar: '01  love  ██████  412' (the first bar in brand colour)."""
    with ui.row().classes("w-full items-center gap-3 no-wrap"):
        ui.label(f"{index:02d}").classes("w-6 text-xs font-mono text-[#aaa7ae]")
        ui.label(label).classes("w-40 shrink-0 text-[15px] truncate")
        with ui.element("div").classes("flex-1").style(f"height:10px; background:{C['s3']}"):
            ui.element("div").style(f"height:10px; width:{max(2, round(100 * count / (top or 1)))}%; "
                                    f"background:{C['magenta'] if index == 1 else C['teal']}")
        ui.label(f"{count:,}").classes("w-11 text-right text-[13px]")


async def confirm_scrape_without_login(accounts: list[dict]) -> bool:
    """
    Figma "Anonymous Mode Modal": before scraping a platform the person is not signed in to.
    Returns True to go ahead. "Sign in" opens the sign-in page.
    """
    if service.STATE.get("skip_anon_warning"):
        return True
    auth = await run.io_bound(service.auth_status)
    missing = sorted({a["platform"] for a in accounts} - {p for p in ("instagram", "threads") if auth[p]["logged_in"]})
    if not missing:
        return True
    limits = []
    if "instagram" in missing:
        limits.append("Instagram: some comments may be hidden or unavailable")
    if "threads" in missing:
        limits.append("Threads: only a few recent posts load, without full reply threads")
    limits.append("Rate limits and cooldown pauses trigger more often")
    names = " or ".join(p.capitalize() for p in missing)
    with ui.dialog() as dialog, ui.card().classes("bg-[#28232e] gap-5 p-7 w-[600px] max-w-[600px]"):
        with ui.row().classes("items-center gap-2.5"):
            ui.element("div").classes("rounded-full").style("width:10px; height:10px; background:#ff7d8c")
            ui.label("NOT SIGNED IN").classes("text-[13px] font-bold text-[#ff7d8c]")
        ui.label("Scrape without signing in?").classes("text-[22px] font-semibold")
        ui.label(f"You haven't connected {names} yet. Anonymous mode works, with a few limits:").classes(
            "text-base text-[#aaa7ae]")
        with ui.column().classes("w-full gap-2.5 px-4 py-3.5").style("background:#280003; border:1px solid #6b1420"):
            for line in limits:
                ui.label(line).classes("text-[13px] text-[#d5d3d6]")
        dont = ui.checkbox("Don't show this again").props("color=accent")
        with ui.row().classes("w-full items-center gap-2.5 no-wrap"):
            btn("Cancel", "close", "ghost", lambda: dialog.submit(None))
            ui.space()
            btn("Scrape anonymously", "play_arrow", "secondary", lambda: dialog.submit("go"))
            btn("Sign in", "person_outline", "primary", lambda: dialog.submit("signin"))
    answer = await dialog
    if answer == "go" and dont.value:
        service.STATE["skip_anon_warning"] = True
        service.save_state()
    if answer == "signin":
        ui.navigate.to("/signin")
    return answer == "go"


async def pick_profile() -> dict | None:
    """'Change profile' dialog: choose one of the saved profiles. Returns {'platform', 'username'} or None."""
    with ui.dialog() as dialog, ui.card().classes("bg-[#28232e] gap-4 p-6 w-[480px]"):
        ui.label("Choose a profile").classes("text-lg font-semibold")
        box = ui.column().classes("w-full gap-2")
        with box:
            with ui.row().classes("items-center gap-2 text-[#aaa7ae]"):
                ui.spinner(size="sm", color="accent")
                ui.label("Loading saved profiles…")
        with ui.row().classes("w-full justify-end gap-2") as footer:
            btn("Cancel", None, "ghost", lambda: dialog.submit(None))
    holder: dict = {"rows": []}

    async def fill():
        rows = holder["rows"] = await run.io_bound(service.profile_choices)
        options = {r["key"]: f"@{r['username']} · {'Threads' if r['platform'] == 'threads' else 'IG'} · "
                             f"{r['stored_comments']:,} comments" for r in rows}
        if box.is_deleted:
            return
        box.clear()
        with box:
            if not options:
                ui.label("No saved profiles yet. Scrape one on the Home page first.").classes("text-[#aaa7ae]")
                return
            current = service.STATE.get("current")
            value = service.key_of(current["platform"], current["username"]) if current else None
            select = ui.select(options, value=value if value in options else None, with_input=True,
                               label="Profile").props("outlined dark color=accent").classes("w-full")
        with footer:
            btn("Open", "check", "primary", lambda: dialog.submit(select.value))

    background_tasks.create(fill(), name="profile-picker")
    key = await dialog
    if not key:
        return None
    platform, username = key.split(":", 1)
    row = next((r for r in holder["rows"] if r["key"] == key), None)
    username = row["username"] if row else username
    service.set_current(platform, username)
    return {"platform": platform, "username": username}
