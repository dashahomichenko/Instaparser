"""Database (Figma: "Database"): what is saved in PostgreSQL, how big the tables are, and recent scraping runs."""
from datetime import datetime

from nicegui import run, ui

from gui import service
from gui.layout import badge, btn, page_frame, page_header, stat_card


@ui.page("/database", title="Instaparser · Database")
def database_page():
    with page_frame("Database"):
        DatabaseView()


def run_profiles(r: dict) -> str:
    names = r.get("profiles")
    if not names:
        n = r.get("accounts", 0)
        return f"{n} account" if n == 1 else f"{n} accounts"
    text = ", ".join(f"@{n}" for n in names[:3])
    return text + (f" +{r['accounts'] - 3} more" if r.get("accounts", 0) > 3 else "")


def run_date(at: str) -> str:
    try:
        return datetime.fromisoformat(at).strftime("%b %d, %H:%M")
    except (TypeError, ValueError):
        return str(at or "—")


def table(title: str, columns: list[tuple[str, str]], rows: list[list[str]], empty: str):
    """Figma table: title, mono column names, then rows split by thin lines. columns: (name, width class)."""
    with ui.column().classes("w-full gap-0 py-2 rounded bg-[#28232e]"):
        ui.label(title).classes("text-lg font-semibold px-6 py-3")
        with ui.row().classes("w-full gap-4 px-6 py-3 no-wrap border-t border-[#49404f]"):
            for name, width in columns:
                ui.label(name).classes(f"{width} text-[11px] font-mono font-bold uppercase tracking-[1.2px] "
                                       "text-[#aaa7ae]")
        if not rows:
            ui.label(empty).classes("w-full px-6 py-3 text-[13px] text-[#aaa7ae] border-t border-[#49404f]")
        for row in rows:
            with ui.row().classes("w-full gap-4 px-6 py-3 no-wrap border-t border-[#49404f]"):
                for (_, width), value in zip(columns, row):
                    ui.label(value).classes(f"{width} text-[13px] truncate")


class DatabaseView:
    def __init__(self):
        self.data: dict | None = None
        right = page_header("Export / Database", "Your saved data",
                            "Everything collected is stored in PostgreSQL on this computer.")
        with right:
            with ui.row().classes("items-center gap-3 no-wrap"):
                self.status = ui.row()
                btn("Reconnect", "sync", "secondary", self.reconnect)
        with ui.row().classes("w-full gap-5 no-wrap"):
            self.cards = {key: stat_card(title) for key, title in (("profiles", "Profiles"), ("posts", "Posts"),
                                                                   ("comments", "Comments"), ("size", "Size on disk"))}
        self.tables()
        btn("Open saved profiles", "person_outline", "primary", lambda: ui.navigate.to("/profiles"))
        ui.timer(0.05, self.load, once=True)

    async def load(self):
        self.data = d = await run.io_bound(service.database_overview)
        self.status.clear()
        with self.status:
            if d["db"]:
                badge(f"Online · port {d['port']}" if d["port"] else "Online", "positive")
            else:
                badge("Offline", "negative")
        last = d["last_run"] or {}
        ig, th = d["instagram"].get("profiles", 0), d["threads"].get("profiles", 0)
        values = {
            "profiles": (f"{d['profiles']:,}", f"IG {ig:,} · Threads {th:,}" if d["db"] else "in memory only"),
            "posts": (f"{d['posts']:,}", f"+{last['posts_delta']:,} new" if last.get("posts_delta") else "in all profiles"),
            "comments": (service.compact_number(d["comments"]),
                         f"+{last['comments_delta']:,} last run" if last.get("comments_delta") else "in all profiles"),
            "size": (service.human_size(d["size"]), d["where"] if d["db"] else "database is offline"),
        }
        for key, (value, sub) in values.items():
            self.cards[key][0].set_text(value)
            self.cards[key][1].set_text(sub)
        self.tables.refresh()

    @ui.refreshable_method
    def tables(self):
        d = self.data
        if d is None:
            with ui.row().classes("items-center gap-2 text-[#aaa7ae] py-4"):
                ui.spinner(size="md", color="accent")
                ui.label("Reading the database…")
            return
        rows = [[t["name"], f"{t['rows']:,}" if d["db"] else "—", t["contains"]] for t in d["tables"]]
        table("Tables", [("Table", "w-[220px] shrink-0"), ("Rows", "w-[160px] shrink-0"), ("Contains", "flex-1")],
              rows, "")
        runs = [[run_date(r.get("at")), run_profiles(r), f"{r.get('posts', 0):,}", f"{r.get('comments', 0):,}",
                 service.clock(r.get("elapsed"))] for r in d["runs"]]
        table("Recent runs", [("Date", "w-[160px] shrink-0"), ("Profiles", "flex-1 min-w-0"),
                              ("Posts", "w-[100px] shrink-0"), ("Comments", "w-[100px] shrink-0"),
                              ("Time", "w-[100px] shrink-0")], runs, "No runs yet.")

    def reconnect(self):
        """The database status in the sidebar follows the connection and reloads the page when it is done."""
        job = service.start_db_connect()
        ui.notify(job.message if job.active else "Connecting the database…", type="info")
