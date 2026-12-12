"""BM25 search (Figma: "BM25 Search"): rank the collected comments of a profile by a query."""
import webbrowser

from nicegui import run, ui

from gui import service
from gui.analysis import change_profile, choose_profile_prompt, current_profile
from gui.layout import C, badge, btn, page_frame, page_header

TOP_K = 15


@ui.page("/search", title="Instaparser · BM25 search")
def search_page(p: str = "", q: str = ""):
    with page_frame("BM25 Search"):
        SearchView(p, q)


class SearchView:
    def __init__(self, key: str, query: str):
        self.cur = current_profile(key)
        self.query = query
        self.result = None
        self.searching = False
        self.error = ""
        right = page_header("Analysis / BM25 search", "Search collected comments",
                            "Ranks comments by relevance to your query using Okapi BM25 over lemmatized text, so word "
                            "forms match (люблю finds любов, любити).")
        with right:
            self.corpus = ui.row()
            with self.corpus:
                badge("Corpus: …", "neutral")
            btn("Change profile", "person_search", "secondary", lambda: change_profile("/search"))
        if not self.cur:
            self.corpus.set_visibility(False)
            choose_profile_prompt("/search", "search its comments")
            return
        with ui.row().classes("w-full gap-3 no-wrap"):
            self.input = ui.input(placeholder="e.g. доставка, подарунок, ціна", value=query).props(
                "outlined dark color=accent").classes("flex-1").on("keydown.enter", self.search)
            with self.input.add_slot("prepend"):
                ui.icon("search", size="18px")
            self.search_btn = btn("Search", "search", "primary", self.search)
        self.results()
        ui.timer(0.05, self.load, once=True)

    async def load(self):
        n = await run.io_bound(service.corpus_size, self.cur["platform"], self.cur["username"])
        self.corpus.clear()
        with self.corpus:
            badge(f"Corpus: {n:,} comments", "neutral")
        if self.query:
            await self.search()

    async def search(self):
        query = (self.input.value or "").strip()
        if not query:
            ui.notify("Type a word or a phrase first.", type="warning")
            return
        self.query, self.searching, self.error = query, True, ""
        self.search_btn.props("loading")
        self.results.refresh()
        try:
            self.result = await run.io_bound(service.bm25_search, self.cur["platform"], self.cur["username"], query,
                                             TOP_K)
        except Exception as e:
            self.error = str(e)
        self.searching = False
        self.search_btn.props(remove="loading")
        self.results.refresh()

    @ui.refreshable_method
    def results(self):
        with ui.column().classes("w-full rounded bg-[#28232e] gap-0"):
            with ui.row().classes("w-full items-center justify-between px-6 py-4").style(
                    f"border-bottom:1px solid {C['line']}"):
                ui.label(f"Top {TOP_K} matches").classes("text-lg font-semibold")
                if self.query:
                    ui.label(f"“{self.query}” · @{self.cur['username']}").classes("text-[13px] text-[#aaa7ae]")
            if self.searching:
                with ui.row().classes("items-center gap-2 px-6 py-6 text-[#aaa7ae]"):
                    ui.spinner(size="md", color="accent")
                    ui.label("Searching… the first search of a profile builds its index (a few seconds for large ones).")
                return
            if self.error:
                ui.label(f"Search failed: {self.error}").classes("px-6 py-6 text-[#ff7d8c]")
                return
            if self.result is None:
                ui.label("Type a query above and press Enter.").classes("px-6 py-6 text-[#aaa7ae]")
                return
            rows = self.result["rows"]
            if not self.result["corpus"]:
                ui.label("This profile has no comments yet. Scrape it, or import comments on its profile page.").classes(
                    "px-6 py-6 text-[#aaa7ae]")
                return
            if not rows:
                ui.label("No comment matches these words. Try another form or a synonym.").classes(
                    "px-6 py-6 text-[#aaa7ae]")
                return
            with ui.row().classes("w-full gap-4 px-6 py-2.5 text-[11px] font-bold text-[#aaa7ae] no-wrap").style(
                    f"border-bottom:1px solid {C['line']}"):
                ui.label("#").classes("w-6")
                ui.label("SCORE").classes("w-16")
                ui.label("AUTHOR").classes("w-40")
                ui.label("COMMENT").classes("flex-1")
                ui.label("POST CODE").classes("w-32")
            for i, r in enumerate(rows, 1):
                with ui.row().classes("w-full gap-4 px-6 py-3 items-start no-wrap").style(
                        f"border-bottom:1px solid {C['line']}" if i < len(rows) else ""):
                    ui.label(f"{i:02d}").classes("w-6 text-[13px] text-[#aaa7ae]")
                    ui.label(f"{r['score']:.2f}").classes("w-16 text-[13px] font-mono").style(
                        f"color:{C['teal'] if i > 1 else C['blush']}")
                    ui.label(f"@{r['author']}").classes("w-40 text-[15px] font-medium truncate")
                    ui.label(r["comment"]).classes("flex-1 text-[15px]")
                    code = ui.label(r["shortcode"]).classes("w-32 text-[13px] text-[#aaa7ae] truncate")
                    if r["url"]:
                        code.classes("cursor-pointer hover:underline").on("click", lambda u=r["url"]: webbrowser.open(u))
