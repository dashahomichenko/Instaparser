"""Audience: suspicious accounts, loyal commenters, post topics and a dossier on one commenter."""
from nicegui import run, ui

from gui import service
from gui.analysis import change_profile, choose_profile_prompt, current_profile
from gui.layout import C, badge, btn, page_frame, page_header, profile_href, stat_card

TABS = {"suspicious": "Suspicious", "loyal": "Loyal commenters", "topics": "Post topics", "dossier": "Dossier"}


@ui.page("/audience", title="Instaparser · Audience")
def audience_page(p: str = "", tab: str = "suspicious", u: str = ""):
    with page_frame("Audience"):
        AudienceView(p, tab if tab in TABS else "suspicious", u)


def card(title: str, sub: str = ""):
    """A dark panel with a title; use as `with card("Title"):`."""
    box = ui.column().classes("w-full gap-2.5 px-6 py-5 rounded bg-[#28232e]")
    with box:
        with ui.row().classes("w-full items-baseline gap-3 no-wrap"):
            ui.label(title).classes("text-lg font-semibold")
            if sub:
                ui.label(sub).classes("text-[13px] text-[#aaa7ae]")
    return box


def rows_table(columns: list[tuple[str, str]], rows: list[list], empty: str, on_click=None):
    """Simple table: column names, then rows. on_click(row_index) makes rows clickable."""
    with ui.row().classes("w-full gap-4 py-2 no-wrap border-b border-[#49404f]"):
        for name, width in columns:
            ui.label(name).classes(f"{width} text-[11px] font-mono font-bold uppercase tracking-[1.2px] text-[#aaa7ae]")
    if not rows:
        ui.label(empty).classes("text-[13px] text-[#aaa7ae] py-2")
    for i, row in enumerate(rows):
        line = ui.row().classes("w-full gap-4 py-2 no-wrap border-b border-[#3a3340]")
        if on_click:
            line.classes("cursor-pointer hover:bg-[#302a37]").on("click", lambda i=i: on_click(i))
        with line:
            for (_, width), value in zip(columns, row):
                ui.label(str(value)).classes(f"{width} text-[13px] truncate")


def chip(text: str, on_click=None):
    c = ui.label(text).classes("px-2.5 py-1 rounded text-[13px] bg-[#302a37] border border-[#49404f]")
    if on_click:
        c.classes("cursor-pointer hover:border-[#c6aebd]").on("click", on_click)
    return c


def plural(n: int, word: str) -> str:
    return f"{n:,} {word}" if n == 1 else f"{n:,} {word}s"


def date_text(d) -> str:
    return d.strftime("%b %d, %Y") if d is not None else "—"


class AudienceView:
    def __init__(self, key: str, tab: str, user: str):
        self.cur = current_profile(key)
        self.tab = tab
        self.data: dict | None = None
        self.topics: list | None = None
        self.person = user.strip().lstrip("@").lower()
        self.dossier: dict | None = None
        self.dossier_done = False
        self.error = ""
        right = page_header("Analysis / Audience", "Who comments",
                            "Suspicious accounts, loyal commenters and everything about one person.")
        with right:
            btn("Change profile", "person_search", "secondary", lambda: change_profile("/audience"))
        if not self.cur:
            choose_profile_prompt("/audience", "see who comments on it")
            return
        self.content()
        # timers live here, outside content(): a timer made inside a clicked chip dies when content() redraws
        self.timers = ui.element("div").classes("hidden")
        self.start_loading()

    def start_loading(self):
        with self.timers:
            ui.timer(0.05, self.load, once=True)

    @property
    def name(self) -> str:
        return f"@{self.cur['username']} · {'Threads' if self.cur['platform'] == 'threads' else 'IG'}"

    async def load(self):
        try:
            if self.tab == "topics":
                if self.topics is None:
                    self.topics = await run.io_bound(service.post_topics, self.cur["platform"], self.cur["username"])
            elif self.tab == "dossier":
                if self.person and not self.dossier_done:
                    self.dossier = await run.io_bound(service.dossier, self.cur["platform"], self.cur["username"],
                                                      self.person)
                    self.dossier_done = True
            elif self.data is None:
                self.data = await run.io_bound(service.audience, self.cur["platform"], self.cur["username"])
        except Exception as e:
            self.error = str(e)
        self.content.refresh()

    def open_tab(self, tab: str):
        self.tab = tab
        self.content.refresh()
        self.start_loading()

    def look_up(self, name: str):
        self.person = str(name or "").strip().lstrip("@").lower()
        self.dossier, self.dossier_done = None, False
        self.open_tab("dossier")

    # ------------------------------------------------------------------ page
    @ui.refreshable_method
    def content(self):
        with ui.row().classes("w-full items-center gap-3"):
            for key, title in TABS.items():
                active = key == self.tab
                with ui.row().classes("items-center px-2.5 py-1.5 cursor-pointer no-wrap").style(
                        f"background:{C['magenta'] if active else C['mag_dkr']}").on(
                        "click", lambda k=key: self.open_tab(k)):
                    ui.label(title).classes("text-[13px]").style(f"color:{C['on_brand'] if active else C['blush']}")
            ui.space()
            badge(self.name, "neutral")
        if self.error:
            ui.label(f"Something went wrong: {self.error}").classes("text-[#ff7d8c]")
            return
        {"suspicious": self.suspicious, "loyal": self.loyal, "topics": self.post_topics,
         "dossier": self.person_dossier}[self.tab]()

    def loading(self, text: str):
        with ui.row().classes("items-center gap-2 text-[#aaa7ae] py-6"):
            ui.spinner(size="md", color="accent")
            ui.label(text)

    def no_comments(self) -> bool:
        if self.data is not None and not self.data["comments"]:
            ui.label("No comments yet. Scrape the profile first.").classes("text-[#aaa7ae] py-6")
            return True
        return False

    # ------------------------------------------------------------------ tabs
    def suspicious(self):
        d = self.data
        if d is None:
            return self.loading("Looking for suspicious accounts…")
        if self.no_comments():
            return
        with ui.row().classes("w-full gap-5 no-wrap"):
            for title, value, sub in (("Tag many people", len(d["tag_farms"]), "10+ different accounts tagged"),
                                      ("Same text", len(d["copy_paste"]), "groups of 3+ accounts"),
                                      ("Digit usernames", len(d["digit_names"]), "5+ digits in a row")):
                v, s = stat_card(title)
                v.set_text(f"{value:,}")
                s.set_text(sub)
        with card("Tag many people", "often giveaway hunters or spam"):
            rows_table([("Account", "flex-1"), ("People tagged", "w-32"), ("Tags in total", "w-32")],
                       [[f"@{n}", f"{people:,}", f"{total:,}"] for n, people, total in d["tag_farms"]],
                       "Nobody tags 10 or more different people.",
                       lambda i: self.look_up(d["tag_farms"][i][0]))
        with card("Same text from several accounts", "a sign of bots"):
            if not d["copy_paste"]:
                ui.label("No long comment is repeated by 3 or more accounts.").classes("text-[13px] text-[#aaa7ae]")
            for text, authors in d["copy_paste"]:
                with ui.column().classes("w-full gap-1.5 py-2 border-b border-[#3a3340]"):
                    ui.label(f"“{text[:200]}”").classes("text-[13px] text-[#d5d3d6]")
                    with ui.row().classes("gap-1.5"):
                        for a in authors[:12]:
                            chip(f"@{a}", lambda a=a: self.look_up(a))
                        if len(authors) > 12:
                            ui.label(f"+{len(authors) - 12} more").classes("text-[13px] text-[#aaa7ae] self-center")
        with card("Usernames with 5+ digits", plural(len(d["digit_names"]), "account")):
            if not d["digit_names"]:
                ui.label("None.").classes("text-[13px] text-[#aaa7ae]")
            with ui.row().classes("gap-1.5"):
                for a in d["digit_names"][:60]:
                    chip(f"@{a}", lambda a=a: self.look_up(a))
                if len(d["digit_names"]) > 60:
                    ui.label(f"+{len(d['digit_names']) - 60} more").classes("text-[13px] text-[#aaa7ae] self-center")

    def loyal(self):
        d = self.data
        if d is None:
            return self.loading("Counting commenters…")
        if self.no_comments():
            return
        with ui.row().classes("w-full gap-6 no-wrap items-start"):
            with ui.column().classes("w-[420px] shrink-0"):
                with card("Loyal commenters", "under 2+ different posts"):
                    rows_table([("Account", "flex-1"), ("Posts", "w-16"), ("Comments", "w-20")],
                               [[r["author"], f"{r['posts']:,}", f"{r['comments']:,}"] for r in d["loyal"]],
                               "Nobody comments under more than one post.",
                               lambda i: self.look_up(d["loyal"][i]["author"]))
            with ui.column().classes("flex-1 min-w-0"):
                with card("Posts with the same commenters", "overlap = shared people / everyone under both"):
                    rows_table([("Post A", "flex-1"), ("Post B", "flex-1"), ("Shared", "w-16"), ("Overlap", "w-16")],
                               [[f"{r['post_a']}  {r['date_a']}", f"{r['post_b']}  {r['date_b']}", f"{r['shared']:,}",
                                 f"{r['jaccard_%']}%"] for r in d["overlap"]],
                               "No two posts share 2 or more commenters.")

    def post_topics(self):
        rows = self.topics
        if rows is None:
            return self.loading("Finding the key words of each post… (big profiles take a minute)")
        with card("Post topics", f"key words of the {len(rows)} newest posts, from the caption and comments"):
            if not rows:
                ui.label("No posts with text yet.").classes("text-[13px] text-[#aaa7ae]")
            for r in rows:
                with ui.row().classes("w-full gap-4 py-2.5 no-wrap items-start border-b border-[#3a3340]"):
                    with ui.column().classes("w-36 shrink-0 min-w-0 overflow-hidden gap-0"):
                        ui.label(date_text(r["date"])).classes("text-[13px]")
                        # Threads codes are long: cut them with "…" inside the column, full code on hover
                        ui.label(r["shortcode"]).classes(
                            "w-full text-[11px] font-mono text-[#aaa7ae] truncate").tooltip(r["shortcode"])
                    with ui.column().classes("flex-1 min-w-0 gap-1.5"):
                        with ui.row().classes("gap-1.5"):
                            for w in r["lemmas"]:
                                chip(w)
                        if r["caption"]:
                            ui.label(r["caption"][:160]).classes("text-[13px] text-[#aaa7ae] truncate w-full")

    def person_dossier(self):
        with ui.row().classes("w-full items-center gap-3 no-wrap"):
            box = ui.input(placeholder="Username of a commenter", value=self.person).props(
                "outlined dense dark color=accent").classes("w-80")
            with box.add_slot("prepend"):
                ui.icon("alternate_email", size="18px")
            box.on("keydown.enter", lambda: self.look_up(box.value))
            btn("Look up", "person_search", "primary", lambda: self.look_up(box.value))
        if not self.person:
            ui.label("Type a username, or click an account in the other tabs.").classes("text-[#aaa7ae] py-4")
            return
        if not self.dossier_done:
            return self.loading(f"Looking for @{self.person}…")
        d = self.dossier
        if d is None:
            ui.label(f"@{self.person} doesn't comment here and nobody tags them.").classes("text-[#aaa7ae] py-4")
            return
        with ui.row().classes("w-full items-center gap-3"):
            ui.label(f"@{d['username']}").classes("text-2xl font-semibold")
            for flag in d["flags"]:
                badge(flag, "warning")
            ui.space()
            btn("Add to scrape queue", "play_arrow", "secondary", self.add_to_queue)
        with ui.row().classes("w-full gap-5 no-wrap"):
            for title, value, sub in (
                    ("Comments", f"{d['comments']:,}", "in this profile"),
                    ("Posts", f"{len(d['posts']):,}", f"of {d['posts_total']:,} posts"),
                    ("Activity", f"#{d['rank']}" if d["rank"] else "—", f"of {d['commenters']:,} commenters"),
                    ("Other profiles", f"{len(d['elsewhere']):,}", "saved in the database")):
                v, s = stat_card(title)
                v.set_text(value)
                s.set_text(sub)
        with ui.row().classes("w-full gap-6 no-wrap items-start"):
            with ui.column().classes("flex-1 min-w-0 gap-5"):
                with card("Comments under", plural(len(d["posts"]), "post")):
                    rows_table([("Date", "w-28"), ("Post", "w-32"), ("Comments", "w-20"), ("Caption", "flex-1")],
                               [[date_text(p["date"]), p["shortcode"], f"{p['comments']:,}", p["caption"][:120]]
                                for p in d["posts"][:15]], "No comments of their own.")
                with card("Example comments"):
                    if not d["samples"]:
                        ui.label("—").classes("text-[13px] text-[#aaa7ae]")
                    for t in d["samples"][:3]:
                        ui.label(f"“{t[:300]}”").classes("text-[13px] text-[#d5d3d6]")
            with ui.column().classes("w-[360px] shrink-0 gap-5"):
                for title, pairs in (("Tags", d["mentions_made"]), ("Tagged by", d["mentioned_by"]),
                                     ("Top words", d["lemmas"])):
                    with card(title):
                        if not pairs:
                            ui.label("—").classes("text-[13px] text-[#aaa7ae]")
                        with ui.row().classes("gap-1.5"):
                            for word, n in pairs:
                                if title == "Top words":
                                    chip(f"{word} · {n}")
                                else:
                                    chip(f"@{word} · {n}", lambda w=word: self.look_up(w))
                with card("Other saved profiles"):
                    if not d["elsewhere"]:
                        ui.label("Not seen in other profiles in the database.").classes("text-[13px] text-[#aaa7ae]")
                    for plat, prof, n in d["elsewhere"][:10]:
                        with ui.row().classes("w-full justify-between no-wrap cursor-pointer hover:text-white").on(
                                "click", lambda pl=plat, pr=prof: ui.navigate.to(profile_href(pl, pr))):
                            ui.label(f"@{prof} · {'Threads' if plat == 'threads' else 'IG'}").classes(
                                "text-[13px] truncate")
                            ui.label(f"{n:,}").classes("text-[13px] font-mono text-[#aaa7ae]")
                    if len(d["elsewhere"]) > 10:
                        ui.label(f"+{len(d['elsewhere']) - 10} more").classes("text-[13px] text-[#aaa7ae]")

    def add_to_queue(self):
        name = self.dossier["username"]
        if service.add_to_queue(self.cur["platform"], name):
            ui.notify(f"@{name} added to the list on Home.", type="positive")
        else:
            ui.notify(f"@{name} is in the list already.", type="info")
