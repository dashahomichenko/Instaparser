"""Text analysis (Figma: "Text Analysis"): lemma and word-pair frequencies, @mentions, word cloud."""
import math
import os
import webbrowser

from nicegui import run, ui

from gui import service
from gui.layout import C, badge, bar_row, btn, page_frame, page_header, panel, pick_profile

SOURCES = {"c": "Comments", "p": "Post captions", "a": "Everything"}
SOURCE_NOTES = {"c": "comments only", "p": "post captions only", "a": "comments + captions"}
CLOUD_COLORS = [C["blush"], C["teal"], C["mauve"], "#b9a3c4"]


@ui.page("/analysis", title="Instaparser · Text analysis")
def analysis_page(p: str = "", source: str = "c"):
    with page_frame("Text Analysis"):
        AnalysisView(p, source)


def current_profile(key: str = "") -> dict | None:
    """?p=platform:username from the URL, or the profile opened last."""
    if key and ":" in key:
        platform, username = key.split(":", 1)
        service.set_current(platform, username)
    return service.STATE.get("current")


async def change_profile(path: str):
    if await pick_profile():
        ui.navigate.to(path)


def choose_profile_prompt(path: str, what: str):
    with ui.column().classes("w-full items-start gap-3 p-6 rounded bg-[#28232e]"):
        ui.label("No profile open").classes("text-lg font-semibold")
        ui.label(f"Choose a saved profile to {what}.").classes("text-[#aaa7ae]")
        btn("Choose profile", "person_search", "primary", lambda: change_profile(path))


class AnalysisView:
    def __init__(self, key: str, source: str):
        cur = current_profile(key)
        scope = service.analysis_scope()
        if key and cur:  # opened for one profile (e.g. from its page): count just that one
            scope = {"all": False, "keys": [service.key_of(cur["platform"], cur["username"])]}
        self.all_profiles, self.keys = scope["all"], scope["keys"]
        self.progress: dict = {}
        self.wanted = 0  # number of the latest request: older ones are dropped when they finish
        self.source = source if source in SOURCES else "c"
        self.result = None
        self.error = ""
        right = page_header("Analysis / Text analysis", "What people are saying",
                            "Top words, word pairs and @mentions.")
        with right:
            self.scope_badge = ui.row()
        labels = {k: f"@{k.split(':', 1)[1]}" for k in self.keys}
        with ui.row().classes("w-full items-center gap-4 no-wrap"):
            ui.label("ACCOUNTS").classes("text-[13px] font-bold text-[#aaa7ae] shrink-0")
            self.select = ui.select(labels, value=list(self.keys), multiple=True, with_input=True,
                                    on_change=self.scope_changed).props(
                "outlined dense dark use-chips options-dense").classes("flex-1 min-w-0 profile-picker")
            self.all_switch = ui.switch("All accounts", value=self.all_profiles,
                                        on_change=self.scope_changed).props("color=accent").classes("shrink-0")
        self.select.set_enabled(not self.all_profiles)
        ui.add_css(".profile-picker .q-chip { background: #4a3b4f; color: #f3e9f0; }")
        self.filling = False
        self.update_badge()
        self.content()
        ui.timer(0.05, self.fill_picker, once=True)
        ui.timer(0.05, self.load, once=True)
        ui.timer(0.5, self.show_progress)

    # ------------------------------------------------------------------ accounts
    async def fill_picker(self):
        rows = await run.io_bound(service.profile_choices)
        labels = {r["key"]: f"@{r['username']} · {'Threads' if r['platform'] == 'threads' else 'IG'} · "
                            f"{r['stored_comments']:,}" for r in rows}
        for k in self.keys:  # a profile kept only in memory (database offline) still shows up
            labels.setdefault(k, f"@{k.split(':', 1)[1]}")
        self.filling = True
        self.select.set_options(labels, value=list(self.keys))
        self.filling = False

    async def scope_changed(self):
        if self.filling:
            return
        self.all_profiles = bool(self.all_switch.value)
        self.keys = list(self.select.value or [])
        self.select.set_enabled(not self.all_profiles)
        service.set_analysis_scope(self.all_profiles, self.keys)
        self.update_badge()
        await self.load()

    def scope_name(self) -> str:
        if self.all_profiles:
            return "all_accounts"
        return self.keys[0].split(":", 1)[1] if len(self.keys) == 1 else f"{len(self.keys)}_accounts"

    def update_badge(self):
        self.scope_badge.clear()
        with self.scope_badge:
            if self.all_profiles:
                badge("All accounts", "neutral")
            elif len(self.keys) == 1:
                platform, name = self.keys[0].split(":", 1)
                badge(f"@{name} · {'Threads' if platform == 'threads' else 'IG'}", "neutral")
            elif self.keys:
                badge(f"{len(self.keys)} accounts", "neutral")
            else:
                badge("Choose accounts", "warning")

    def show_progress(self):
        label = getattr(self, "progress_label", None)
        if self.result is None and label is not None and not label.is_deleted and self.progress.get("total"):
            label.set_text(f"Counting words… {self.progress['done']:,} of {self.progress['total']:,} texts")

    async def load(self):
        self.wanted += 1
        mine = self.wanted
        self.result, self.error, self.progress = None, "", {}
        self.content.refresh()
        if not self.all_profiles and not self.keys:
            return
        try:
            result, error = await run.io_bound(service.text_analysis, self.all_profiles, list(self.keys),
                                               self.source, self.progress), ""
        except Exception as e:
            result, error = None, str(e)
        if mine != self.wanted:
            return  # the accounts or the source changed meanwhile
        self.result, self.error = result, error
        self.content.refresh()

    async def set_source(self, source: str):
        if source != self.source:
            self.source = source
            await self.load()

    @ui.refreshable_method
    def content(self):
        r = self.result
        with ui.row().classes("w-full items-center gap-3"):
            ui.label("ANALYZE").classes("text-[13px] font-bold text-[#aaa7ae]")
            for key, name in SOURCES.items():
                active = key == self.source
                count = r["sources"][key] if r else None
                with ui.row().classes("items-center gap-1.5 px-2.5 py-1.5 cursor-pointer no-wrap").style(
                        f"background:{C['magenta'] if active else C['mag_dkr']}").on(
                        "click", lambda k=key: self.set_source(k)):
                    ui.label(name).classes("text-[13px]").style(f"color:{C['on_brand'] if active else C['blush']}")
                    if count is not None:
                        ui.label(f"{count:,}").classes("text-[11px] font-bold").style(
                            f"color:{C['blush'] if active else C['dim']}")
        if self.error:
            ui.label(f"Analysis failed: {self.error}").classes("text-[#ff7d8c]")
            return
        if not self.all_profiles and not self.keys:
            ui.label("Choose one or more accounts above, or switch on All accounts.").classes("text-[#aaa7ae] py-6")
            return
        if r is None:
            with ui.row().classes("items-center gap-2 text-[#aaa7ae] py-6"):
                ui.spinner(size="md", color="accent")
                self.progress_label = ui.label("Analysing texts…")
            return
        if not r["texts"]:
            ui.label("No texts yet. Scrape the profile first.").classes(
                "text-[#aaa7ae] py-6")
            return
        with ui.row().classes("w-full gap-5 no-wrap"):
            for title, value, sub in (("Texts analyzed", r["texts"], SOURCE_NOTES[self.source] + " · UA + EN"),
                                      ("Unique lemmas", r["unique_lemmas"], "initial word forms"),
                                      ("Word pairs", r["pairs_2plus"], "seen 2+ times"),
                                      ("Mentioned accounts", r["mentioned_accounts"], f"{r['mentions_total']:,} @mentions")):
                with ui.column().classes("flex-1 gap-2 px-[22px] py-5 rounded bg-[#28232e] min-w-0"):
                    ui.label(title).classes("text-[11px] font-bold uppercase text-[#aaa7ae]")
                    ui.label(f"{value:,}").classes("text-[36px] leading-10 font-medium")
                    ui.label(sub).classes("text-xs text-[#aaa7ae]")
        with ui.row().classes("w-full gap-6 no-wrap items-start"):
            with panel("Top lemmas", f"top {len(r['lemmas'])}", "flex-1 min-w-0"):
                top = r["lemmas"][0][1] if r["lemmas"] else 1
                for i, (word, n) in enumerate(r["lemmas"], 1):
                    bar_row(i, word, n, top)
            with panel("Top word pairs", f"top {len(r['pairs'])} bigrams", "flex-1 min-w-0"):
                if not r["pairs"]:
                    ui.label("No repeated word pairs.").classes("text-[13px] text-[#aaa7ae]")
                top = r["pairs"][0][1] if r["pairs"] else 1
                for i, (pair, n) in enumerate(r["pairs"], 1):
                    bar_row(i, pair, n, top)
        with ui.row().classes("w-full gap-6 no-wrap items-start"):
            with panel("Most mentioned accounts", f"top {len(r['mentions'])}", "w-[430px] shrink-0"):
                if not r["mentions"]:
                    ui.label("Nobody is @mentioned in these texts.").classes("text-[13px] text-[#aaa7ae]")
                only_threads = not self.all_profiles and all(k.startswith("threads:") for k in self.keys)
                site = "threads.com/@" if only_threads else "instagram.com/"
                for name, n in r["mentions"]:
                    with ui.row().classes("w-full justify-between no-wrap cursor-pointer hover:text-white").on(
                            "click", lambda u=name: webbrowser.open(f"https://www.{site}{u}")):
                        ui.label(f"@{name}").classes("text-[15px] truncate")
                        ui.label(f"{n:,}").classes("text-[13px] text-[#aaa7ae]")
            with panel("Word cloud", f"top {len(r['cloud'])} lemmas", "flex-1 min-w-0"):
                self.cloud(r["cloud"][:40])
                self.save_row()

    def cloud(self, words: list[tuple[str, int]]):
        with ui.row().classes("w-full justify-center items-center content-center gap-x-4 gap-y-1 px-6 py-6 "
                              "min-h-[270px]").style("background:#1f2526"):
            if not words:
                ui.label("No words yet.").classes("text-[#aaa7ae]")
                return
            top = words[0][1]
            # biggest words in the middle, smaller ones on both sides
            arranged = words[1::2][::-1] + words[0::2]
            for word, n in arranged:
                size = 13 + 33 * math.sqrt(n / top)
                ui.label(word).classes("font-semibold leading-tight").style(
                    f"font-size:{size:.0f}px; color:{CLOUD_COLORS[sum(map(ord, word)) % len(CLOUD_COLORS)]}; "
                    f"opacity:{0.65 + 0.35 * n / top:.2f}").tooltip(f"{n:,}")

    def save_row(self):
        default = os.path.join(service.reports_dir(), f"wordcloud_{self.scope_name()}.png")
        with ui.row().classes("w-full items-center gap-3 no-wrap"):
            path = ui.input(value=default).props("outlined dense dark color=accent").classes("flex-1")
            with path.add_slot("prepend"):
                ui.icon("image", size="18px")

            async def save():
                try:
                    out = await run.io_bound(service.save_wordcloud, self.result, path.value or default)
                except Exception as e:
                    ui.notify(str(e), type="negative", multi_line=True)
                    return
                ui.notify(f"Saved {out}", type="positive", multi_line=True)
                service.open_path(out)

            btn("Save PNG", "download", "primary", save)
