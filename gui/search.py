"""BM25 search (Figma: "BM25 Search"): rank the collected comments of one, several or all profiles by a query."""
import webbrowser

from nicegui import run, ui

from gui import service
from gui.analysis import current_profile
from gui.layout import C, badge, btn, page_frame, page_header

TOP_K = 15
STAGES = {"loading": "Loading comments…", "indexing": "Almost ready…"}


@ui.page("/search", title="Instaparser · BM25 search")
def search_page(p: str = "", q: str = ""):
    with page_frame("BM25 Search"):
        SearchView(p, q)


class SearchView:
    def __init__(self, key: str, query: str):
        cur = current_profile(key)
        scope = service.search_scope()
        if key and cur:  # opened for one profile (e.g. from its page): search just that one
            scope = {"all": False, "keys": [service.key_of(cur["platform"], cur["username"])]}
        self.all_profiles, self.keys = scope["all"], scope["keys"]
        self.labels: dict[str, str] = {k: f"@{k.split(':', 1)[1]}" for k in self.keys}
        self.query = query
        self.result = None
        self.searched_scope = None
        self.searching = False
        self.error = ""
        self.progress: dict = {}
        self.rows: list[dict] = []  # saved profiles (for the picker and the corpus size)

        right = page_header("Analysis / BM25 search", "Search collected comments",
                            "Find comments by words, in any word form.")
        with right:
            self.corpus = ui.row()
            with self.corpus:
                badge("Corpus: …", "neutral")
        with ui.row().classes("w-full gap-3 no-wrap"):
            self.input = ui.input(placeholder="e.g. доставка, подарунок, ціна", value=query).props(
                "outlined dark color=accent").classes("flex-1").on("keydown.enter", self.search)
            with self.input.add_slot("prepend"):
                ui.icon("search", size="18px")
            self.search_btn = btn("Search", "search", "primary", self.search)
        with ui.row().classes("w-full items-center gap-4 no-wrap"):
            ui.label("SEARCH IN").classes("text-[13px] font-bold text-[#aaa7ae] shrink-0")
            self.select = ui.select(self.labels, value=list(self.keys), multiple=True, with_input=True,
                                    on_change=self.scope_changed).props(
                "outlined dense dark use-chips options-dense").classes("flex-1 min-w-0 profile-picker")
            self.all_switch = ui.switch("All profiles", value=self.all_profiles,
                                        on_change=self.scope_changed).props("color=accent").classes("shrink-0")
        self.select.set_enabled(not self.all_profiles)
        ui.add_css(".profile-picker .q-chip { background: #4a3b4f; color: #f3e9f0; }")
        self.update_placeholder()
        self.results()
        ui.timer(0.05, self.load, once=True)
        ui.timer(0.4, self.show_progress)

    # ------------------------------------------------------------------ scope
    async def load(self):
        self.rows = rows = await run.io_bound(service.profile_choices)
        self.labels = {r["key"]: f"@{r['username']} · {'Threads' if r['platform'] == 'threads' else 'IG'} · "
                                 f"{r['stored_comments']:,}" for r in rows}
        for k in self.keys:  # a profile kept only in memory (database offline) still shows up
            self.labels.setdefault(k, f"@{k.split(':', 1)[1]}")
        self.select.set_options(self.labels, value=[k for k in self.keys if k in self.labels])
        self.update_corpus()
        if self.query:
            await self.search()

    def scope_changed(self):
        self.all_profiles = bool(self.all_switch.value)
        self.keys = list(self.select.value or [])
        self.select.set_enabled(not self.all_profiles)
        service.set_search_scope(self.all_profiles, self.keys)
        self.update_placeholder()
        self.update_corpus()

    def update_placeholder(self):
        if self.keys or self.all_profiles:
            self.select.props(remove="placeholder")
        else:
            self.select.props("placeholder='Choose profiles'")

    def update_corpus(self):
        chosen = self.rows if self.all_profiles else [r for r in self.rows if r["key"] in set(self.keys)]
        comments, profiles = sum(r["stored_comments"] for r in chosen), len(chosen)
        self.corpus.clear()
        with self.corpus:
            if self.all_profiles:
                badge(f"Corpus: {comments:,} comments · all {profiles} profiles", "neutral")
            elif profiles:
                badge(f"Corpus: {comments:,} comments" + (f" · {profiles} profiles" if profiles > 1 else ""),
                      "neutral")
            else:
                badge("Choose profiles to search", "warning")

    def scope_text(self) -> str:
        if self.searched_scope and self.searched_scope[0]:
            return "all profiles"
        keys = self.searched_scope[1] if self.searched_scope else self.keys
        names = [f"@{k.split(':', 1)[1]}" for k in keys]
        return ", ".join(names) if len(names) <= 3 else f"{len(names)} profiles"

    # ------------------------------------------------------------------ search
    async def search(self, *_):
        query = (self.input.value or "").strip()
        if not query:
            ui.notify("Type a word or a phrase first.", type="warning")
            return
        if not self.all_profiles and not self.keys:
            ui.notify("Choose a profile first.", type="warning")
            return
        if self.searching:
            return
        self.query, self.searching, self.error = query, True, ""
        self.searched_scope = (self.all_profiles, list(self.keys))
        self.progress.clear()
        self.search_btn.props("loading")
        self.results.refresh()
        try:
            self.result = await run.io_bound(service.search_comments, self.all_profiles, list(self.keys), query,
                                             TOP_K, self.progress)
        except Exception as e:
            self.error = str(e)
        self.searching = False
        self.search_btn.props(remove="loading")
        self.results.refresh()

    def show_progress(self):
        if not self.searching or not hasattr(self, "progress_label") or self.progress_label.is_deleted:
            return
        stage = self.progress.get("stage")
        if stage == "lemmatizing" and self.progress.get("total"):
            done, total = self.progress["done"], self.progress["total"]
            self.progress_label.set_text(f"Preparing comments… {done:,} of {total:,}")
            self.progress_bar.set_value(done / total)
            self.progress_bar.set_visibility(True)
        elif stage in STAGES:
            self.progress_label.set_text(STAGES[stage])

    @ui.refreshable_method
    def results(self):
        many = bool(self.searched_scope and (self.searched_scope[0] or len(self.searched_scope[1]) > 1))
        with ui.column().classes("w-full rounded bg-[#28232e] gap-0"):
            with ui.row().classes("w-full items-center justify-between px-6 py-4").style(
                    f"border-bottom:1px solid {C['line']}"):
                ui.label(f"Top {TOP_K} matches").classes("text-lg font-semibold")
                if self.query and self.searched_scope:
                    ui.label(f"“{self.query}” · {self.scope_text()}").classes("text-[13px] text-[#aaa7ae]")
            if self.searching:
                with ui.column().classes("w-full gap-2 px-6 py-6"):
                    with ui.row().classes("items-center gap-2 text-[#aaa7ae]"):
                        ui.spinner(size="md", color="accent")
                        self.progress_label = ui.label("Searching…")
                    self.progress_bar = ui.linear_progress(0, show_value=False, size="8px", color="accent").props(
                        "square track-color=dark instant-feedback")
                    self.progress_bar.set_visibility(False)
                    ui.label("The first search over many profiles takes a minute.").classes("text-[13px] text-[#aaa7ae]")
                return
            if self.error:
                ui.label(f"Search failed: {self.error}").classes("px-6 py-6 text-[#ff7d8c]")
                return
            if self.result is None:
                ui.label("Type a query above and press Enter.").classes("px-6 py-6 text-[#aaa7ae]")
                return
            rows = self.result["rows"]
            if not self.result["corpus"]:
                ui.label("No comments in these profiles yet.").classes("px-6 py-6 text-[#aaa7ae]")
                return
            similar = self.result.get("similar") or {}
            if similar:
                with ui.column().classes("w-full gap-1 px-6 py-3").style(
                        f"border-bottom:1px solid {C['line']}; background:#332d3b"):
                    missing = ", ".join(f"“{w}”" for w in similar)
                    ui.label(f"Nothing found for {missing}. Searching by similar spelling:").classes(
                        "text-[15px] text-[#f5cd6b]")
                    ui.label("; ".join(f"{w} → {', '.join(opts)}" for w, opts in similar.items())).classes(
                        "text-[13px] text-[#d5d3d6]")
            if not rows:
                with ui.column().classes("px-6 py-6 gap-3"):
                    ui.label(f"Nothing found in {self.result['corpus']:,} comments.").classes("text-[#d5d3d6]")
                    ui.label("Try another word.").classes("text-[13px] text-[#aaa7ae]")
                    if not self.searched_scope[0]:
                        btn("Search all profiles", "travel_explore", "secondary", self.search_all).classes(
                            "self-start")
                return
            with ui.row().classes("w-full gap-4 px-6 py-2.5 text-[11px] font-bold text-[#aaa7ae] no-wrap").style(
                    f"border-bottom:1px solid {C['line']}"):
                ui.label("#").classes("w-6")
                ui.label("SCORE").classes("w-16")
                if many:
                    ui.label("PROFILE").classes("w-40")
                ui.label("AUTHOR").classes("w-40")
                ui.label("COMMENT").classes("flex-1")
                ui.label("POST CODE").classes("w-32")
            for i, r in enumerate(rows, 1):
                with ui.row().classes("w-full gap-4 px-6 py-3 items-start no-wrap").style(
                        f"border-bottom:1px solid {C['line']}" if i < len(rows) else ""):
                    ui.label(f"{i:02d}").classes("w-6 text-[13px] text-[#aaa7ae]")
                    ui.label(f"{r['score']:.2f}").classes("w-16 text-[13px] font-mono").style(
                        f"color:{C['teal'] if i > 1 else C['blush']}")
                    if many:
                        prof = ui.label(f"@{r['profile']}" + (" · Threads" if r["platform"] == "threads" else "")
                                        ).classes("w-40 text-[13px] text-[#c6aebd] truncate cursor-pointer "
                                                  "hover:underline")
                        prof.on("click", lambda p=r: ui.navigate.to(f"/profile/{p['platform']}/{p['profile']}"))
                    ui.label(f"@{r['author']}").classes("w-40 text-[15px] font-medium truncate")
                    ui.label(r["comment"]).classes("flex-1 text-[15px]")
                    code = ui.label(r["shortcode"]).classes("w-32 text-[13px] text-[#aaa7ae] truncate")
                    if r["url"]:
                        code.classes("cursor-pointer hover:underline").on("click", lambda u=r["url"]: webbrowser.open(u))

    async def search_all(self):
        self.all_switch.set_value(True)  # triggers scope_changed
        await self.search()
