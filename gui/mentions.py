"""Mention graph (Figma: "Mention Graph"): who @mentions whom in the comments of a profile."""
import math
import os
from datetime import datetime

from nicegui import run, ui

from gui import service
from gui.analysis import change_profile, choose_profile_prompt, current_profile
from gui.layout import C, badge, btn, page_frame, page_header

FILTERS = {1: "All mentions", 2: "2+ times", 5: "5+ times"}
MAX_NODES = 120  # more accounts than this make the graph unreadable
# (up to this many accounts: smallest node, biggest node, push apart, line length, pull to the middle)
LAYOUTS = [(20, 18, 88, 420, [80, 180], 0.1), (60, 12, 56, 170, [40, 120], 0.15), (MAX_NODES, 8, 36, 70, [20, 70], 0.25)]
CANVAS = "#262b30"


@ui.page("/mentions", title="Instaparser · Mention graph")
def mentions_page(p: str = ""):
    with page_frame("Mention Graph"):
        MentionView(p)


class MentionView:
    def __init__(self, key: str):
        self.cur = current_profile(key)
        self.graph: dict | None = None
        self.error = ""
        self.min_weight = 1
        self.selected = ""
        self.chart = None
        right = page_header("Analysis / Mention graph", "Who tags whom",
                            "Each line is an @mention in a comment. Bigger nodes are mentioned more often.")
        with right:
            with ui.row().classes("gap-3 no-wrap"):
                btn("Change profile", "person_search", "secondary", lambda: change_profile("/mentions"))
                self.png_btn = btn("Export PNG", "download", "primary", self.export_png)
        if not self.cur:
            self.png_btn.disable()
            choose_profile_prompt("/mentions", "see who tags whom in its comments")
            return
        self.content()
        ui.timer(0.05, self.load, once=True)

    async def load(self):
        try:
            self.graph = await run.io_bound(service.mention_graph, self.cur["platform"], self.cur["username"])
        except Exception as e:
            self.error = str(e)
        if self.graph and self.graph["nodes"]:
            nodes = self.graph["nodes"]
            owner = self.graph["owner"]
            self.selected = owner if owner in nodes else max(nodes, key=lambda n: (nodes[n]["mentioned"], n))
        self.content.refresh()

    def set_filter(self, weight: int):
        if weight != self.min_weight:
            self.min_weight = weight
            self.content.refresh()

    def select(self, name: str):
        if self.graph and name in self.graph["nodes"]:
            self.selected = name
            self.side.refresh()

    # ------------------------------------------------------------------ page
    @ui.refreshable_method
    def content(self):
        g = self.graph
        with ui.row().classes("w-full items-center gap-3"):
            ui.label("SHOW").classes("text-[13px] font-bold text-[#aaa7ae]")
            for weight, name in FILTERS.items():
                active = weight == self.min_weight
                with ui.row().classes("items-center gap-1.5 px-2.5 py-1.5 cursor-pointer no-wrap").style(
                        f"background:{C['magenta'] if active else C['mag_dkr']}").on(
                        "click", lambda w=weight: self.set_filter(w)):
                    ui.label(name).classes("text-[13px]").style(f"color:{C['on_brand'] if active else C['blush']}")
                    if g:
                        ui.label(f"{g['counts'][weight]:,}").classes("text-[11px] font-bold").style(
                            f"color:{C['blush'] if active else C['dim']}")
            ui.space()
            badge(f"@{self.cur['username']} · {'Threads' if self.cur['platform'] == 'threads' else 'IG'}", "neutral")
        if self.error:
            ui.label(f"Could not build the graph: {self.error}").classes("text-[#ff7d8c]")
            return
        if g is None:
            with ui.row().classes("items-center gap-2 text-[#aaa7ae] py-6"):
                ui.spinner(size="md", color="accent")
                ui.label("Finding @mentions…")
            return
        if not g["comments"]:
            ui.label("No comments yet. Scrape the profile first.").classes("text-[#aaa7ae] py-6")
            return
        if not g["edges"]:
            ui.label(f"Nobody is @mentioned in {g['comments']:,} comments.").classes("text-[#aaa7ae] py-6")
            return
        view = service.mention_view(g, self.min_weight, MAX_NODES)
        with ui.row().classes("w-full gap-6 no-wrap items-start"):
            with ui.column().classes("flex-1 min-w-0 gap-2"):
                with ui.element("div").classes("w-full rounded").style(f"background:{CANVAS}; height:640px"):
                    if view["edges"]:
                        self.chart = ui.echart(self.chart_options(view), on_point_click=self.clicked).classes(
                            "w-full h-full")
                    else:
                        self.chart = None
                        with ui.column().classes("w-full h-full items-center justify-center"):
                            ui.label(f"No links seen {self.min_weight}+ times.").classes("text-[#aaa7ae]")
                shown = len(view["nodes"])
                ui.label(f"{shown:,} of {view['accounts']:,} accounts · drag to move, scroll to zoom"
                         if shown < view["accounts"] else f"{shown:,} accounts · drag to move, scroll to zoom").classes(
                    "text-[13px] text-[#aaa7ae]")
            with ui.column().classes("w-[360px] shrink-0 gap-5"):
                self.side()

    def chart_options(self, view: dict) -> dict:
        g = self.graph
        nodes = g["nodes"]
        top = max(nodes[n]["mentioned"] for n in view["nodes"]) or 1
        many = len(view["nodes"]) > 40
        _, small, big, repulsion, length, gravity = next(x for x in LAYOUTS if len(view["nodes"]) <= x[0])
        data = []
        for n in view["nodes"]:
            info = nodes[n]
            size = small + (big - small) * math.sqrt(info["mentioned"] / top)
            color = C["magenta"] if n == g["owner"] else (C["blush"] if info["mentions"] else C["teal"])
            data.append({"name": n, "value": info["mentioned"], "symbolSize": round(size, 1),
                         "itemStyle": {"color": color},
                         "label": {"show": not many or size >= big * 0.7, "position": "bottom", "formatter": f"@{n}",
                                   "color": C["mauve"], "fontSize": 15 if size >= 40 else 13,
                                   "fontWeight": 500 if size >= 40 else 400}})
        strongest = max(w for *_, w in view["edges"])
        links = [{"source": a, "target": b, "value": w,
                  "lineStyle": {"width": round(1 + 3 * w / strongest, 2), "opacity": round(0.3 + 0.6 * w / strongest, 2)}}
                 for a, b, w in view["edges"]]
        return {
            "backgroundColor": CANVAS,
            "tooltip": {"formatter": "{b}: {c}", "backgroundColor": C["s2"], "borderColor": C["line"],
                        "textStyle": {"color": C["mauve"]}},
            "series": [{
                "type": "graph", "layout": "force", "roam": True, "draggable": True,
                "data": data, "links": links,
                "force": {"repulsion": repulsion, "edgeLength": length, "gravity": gravity},
                "lineStyle": {"color": "#b7c3c9", "curveness": 0},
                "emphasis": {"focus": "adjacency", "label": {"show": True}},
                "labelLayout": {"hideOverlap": True},
            }],
        }

    def clicked(self, e):
        if e.data_type == "node":
            self.select(e.name)

    @ui.refreshable_method
    def side(self):
        g = self.graph
        info = g["nodes"].get(self.selected) if g else None
        if info:
            with ui.column().classes("w-full gap-2.5 px-6 py-5 rounded bg-[#28232e]"):
                ui.label("SELECTED").classes("text-[13px] font-bold text-[#aaa7ae]")
                ui.label(f"@{self.selected}").classes("text-lg font-semibold")
                times = lambda n: f"{n:,} time" if n == 1 else f"{n:,} times"  # noqa: E731
                for name, value in (("Mentioned", times(info["mentioned"])),
                                    ("Mentions others", times(info["mentions"])),
                                    ("Most linked with", f"@{info['partner']}" if info["partner"] else "—")):
                    with ui.row().classes("w-full justify-between no-wrap"):
                        ui.label(name).classes("text-[13px] text-[#aaa7ae]")
                        ui.label(value).classes("text-[13px] font-mono truncate")
                with ui.row().classes("gap-2"):
                    btn("Dossier", "badge", "secondary", lambda: ui.navigate.to(
                        f"/audience?tab=dossier&u={self.selected}"))
                    btn("Add to scrape queue", "play_arrow", "secondary", self.add_to_queue)
        with ui.column().classes("w-full gap-2.5 px-6 py-5 rounded bg-[#28232e]"):
            ui.label("Strongest links").classes("text-lg font-semibold")
            for a, b, w in (g["edges"][:5] if g else []):
                with ui.row().classes("w-full justify-between no-wrap cursor-pointer hover:text-white").on(
                        "click", lambda n=a: self.select(n)):
                    ui.label(f"{a} → {b}").classes("text-[13px] truncate")
                    ui.label(f"{w:,}").classes("text-[13px] font-mono text-[#aaa7ae]")
        groups = g.get("groups", []) if g else []
        if groups:
            with ui.column().classes("w-full gap-2.5 px-6 py-5 rounded bg-[#28232e]"):
                with ui.row().classes("w-full items-baseline gap-3 no-wrap"):
                    ui.label("Friend groups").classes("text-lg font-semibold")
                    ui.label(f"{len(g['mutual']):,} pairs tag each other").classes("text-[13px] text-[#aaa7ae]")
                for i, group in enumerate(groups[:4], 1):
                    with ui.row().classes("w-full gap-1 items-baseline no-wrap"):
                        ui.label(f"{i}.").classes("text-[13px] text-[#aaa7ae] w-4 shrink-0")
                        with ui.row().classes("gap-x-2 gap-y-0"):
                            for n in group[:6]:
                                ui.label(f"@{n}").classes("text-[13px] cursor-pointer hover:text-white").on(
                                    "click", lambda n=n: self.select(n))
                            if len(group) > 6:
                                ui.label(f"+{len(group) - 6}").classes("text-[13px] text-[#aaa7ae]")

    # ------------------------------------------------------------------ actions
    def add_to_queue(self):
        name = self.selected
        if service.add_to_queue(self.cur["platform"], name):
            ui.notify(f"@{name} added to the list on Home.", type="positive")
        else:
            ui.notify(f"@{name} is in the list already.", type="info")

    async def export_png(self):
        if not self.chart:
            ui.notify("Nothing to save yet.", type="warning")
            return
        try:
            url = await self.chart.run_chart_method(
                "getDataURL", {"type": "png", "pixelRatio": 2, "backgroundColor": CANVAS}, timeout=10)
            name = f"mentions_{self.cur['username']}_{datetime.now():%Y-%m-%d_%H-%M-%S}.png"
            out = await run.io_bound(service.save_png, url, os.path.join(service.reports_dir(), name))
        except Exception as e:
            ui.notify(f"Could not save the picture: {e}", type="negative", multi_line=True)
            return
        ui.notify(f"Saved {out}", type="positive", multi_line=True)
        service.open_path(out)
