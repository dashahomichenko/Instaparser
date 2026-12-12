"""Home dashboard (Figma: "Home Dashboard"): stats, step 1 usernames, step 2 scraping, step 3 giveaway."""
from datetime import datetime

from fastapi.responses import RedirectResponse
from nicegui import run, ui

from gui import service
from gui.layout import (TONES, alert, badge, btn, coming_soon, confirm_scrape_without_login, label_caps, page_frame,
                        platform_tag, profile_href, stat_card)

ACCOUNT_STATES = {  # live job state -> badge
    "queued": ("info", "QUEUED"), "done": ("positive", "DONE"), "db": ("positive", "FROM DB"),
    "limited": ("warning", "RATE LIMIT"), "empty": ("negative", "NO DATA"), "error": ("negative", "ERROR"),
    "skipped": ("neutral", "SKIPPED"),
}


@ui.page("/", title="Instaparser")
def home_page(step: int = 0):
    if not service.STATE.get("onboarded") and not service.auth_status()["any"]:
        return RedirectResponse("/signin")  # first launch: offer to sign in once
    with page_frame("Home"):
        HomeView(step)


class HomeView:
    def __init__(self, open_step: int):
        self.platform = service.STATE["platform"]
        self.accounts: list[dict] = [dict(a) for a in service.STATE.get("queue") or []]
        self.log_seq = 0
        self.job_seen_active = bool(service.JOB and service.JOB.active)
        self.detail = None
        self.analysis = None
        self.ga_result = None
        self.ga_excluded: list[str] = []

        self.build_header()
        self.build_stats()
        with ui.row().classes("w-full gap-6 no-wrap items-start"):
            with ui.column().classes("flex-1 gap-4 min-w-0"):
                self.step1 = self.build_step1(open_step in (0, 1))
                self.step2 = self.build_step2(open_step in (0, 2))
                self.step3 = self.build_step3(open_step in (0, 3))
                self.build_future_steps()
            with ui.column().classes("w-[380px] shrink-0 gap-5"):
                self.side()

        ui.timer(0.05, self.load_initial, once=True)
        ui.timer(1.0, self.tick)
        ui.timer(20.0, self.load_overview)
        if open_step in (1, 2, 3):
            target = {1: self.step1, 2: self.step2, 3: self.step3}[open_step]
            ui.timer(0.4, lambda: ui.run_javascript(
                f'getHtmlElement({target.id}).scrollIntoView({{behavior: "smooth", block: "start"}})'), once=True)

    # ------------------------------------------------------------------ header + stats
    def build_header(self):
        with ui.row().classes("w-full items-end justify-between no-wrap"):
            with ui.column().classes("gap-1.5"):
                ui.label(f"HOME · {self.platform.upper()}").classes("text-[13px] font-bold text-[#c6aebd]")
                ui.label("What are we collecting today?").classes("text-[32px] leading-10 font-bold")
                ui.label("Pick a platform and add your usernames. Scraping, analysis, and giveaways all "
                         "run in one place.").classes("text-base text-[#aaa7ae] max-w-[500px]")
            with ui.row().classes("items-center gap-3 no-wrap"):
                self.db_badge = ui.row().classes("items-center")
                btn("Word Report", "download", "secondary", self.word_report)
                btn("New scrape", "play_arrow", "primary", self.new_scrape)

    def build_stats(self):
        with ui.row().classes("w-full gap-5 no-wrap"):
            self.st_profiles = stat_card("Profiles in DB")
            self.st_posts = stat_card("Posts")
            self.st_comments = stat_card("Comments")
            self.st_run = stat_card("Last run time")

    async def load_initial(self):
        lines, self.log_seq = service.LOG.since(0)
        if lines:
            self.log.push("\n".join(lines[-300:]))
        await self.load_overview()
        await self.recheck_accounts(notify=False)
        await self.load_side()

    async def load_overview(self):
        ov = await run.io_bound(service.overview)
        self.db_badge.clear()
        with self.db_badge:
            badge("Database online", "positive") if ov["db"] else badge("Database offline", "negative")
        self.st_profiles[0].set_text(f"{ov['profiles']:,}")
        ig, th = ov["instagram"].get("profiles", 0), ov["threads"].get("profiles", 0)
        self.st_profiles[1].set_text(f"IG {ig:,} · Threads {th:,}" if ov["db"] else "in memory (DB offline)")
        self.st_posts[0].set_text(service.compact_number(ov["posts"]))
        self.st_comments[0].set_text(service.compact_number(ov["comments"]))
        last, prev = ov["last_run"], ov["prev_run"]
        if last:
            self.st_posts[1].set_text(f"+{last['posts_delta']:,} new last run" if last.get("posts_delta") is not None
                                      else f"{last['posts']:,} collected last run")
            self.st_comments[1].set_text(f"+{last['comments_delta']:,} last run"
                                         if last.get("comments_delta") is not None
                                         else f"{last['comments']:,} collected last run")
            self.st_run[0].set_text(service.clock(last["elapsed"]))
            if prev and prev["elapsed"]:
                diff = round(100 * (prev["elapsed"] - last["elapsed"]) / prev["elapsed"])
                self.st_run[1].set_text(f"{abs(diff)}% {'faster' if diff >= 0 else 'slower'} than last time")
                self.st_run[1].style(f"color:{'#aabdac' if diff >= 0 else '#f5cd6b'}")
            else:
                self.st_run[1].set_text(f"{last['accounts']} profile(s), "
                                        f"{datetime.fromisoformat(last['at']):%b %d, %H:%M}")
        else:
            for card in (self.st_posts, self.st_comments, self.st_run):
                card[1].set_text("no runs yet")

    # ------------------------------------------------------------------ step panels
    def step_panel(self, number: int, title: str, expanded: bool):
        exp = ui.expansion(value=expanded).classes("w-full rounded bg-[#28232e]").props(
            'header-class="px-5 py-4" expand-icon-class="text-[#d5d3d6]"')
        with exp.add_slot("header"):
            with ui.row().classes("w-full items-center no-wrap gap-3.5"):
                with ui.column().classes("gap-0.5"):
                    ui.label(f"STEP {number}").classes("text-[13px] font-bold text-[#c6aebd]")
                    ui.label(title).classes("text-lg font-semibold text-[#d5d3d6]")
                caption = ui.label("").classes("flex-1 text-right text-[13px] text-[#aaa7ae]")
        with exp:
            body = ui.column().classes("w-full gap-4 px-5 pt-4 pb-6")
        return exp, caption, body

    # ------------------------------------------------------------------ step 1: usernames
    def build_step1(self, expanded: bool):
        exp, self.cap1, body = self.step_panel(1, "Add usernames", expanded)
        with body:
            ui.label("Separate usernames by commas, spaces, or new lines. You can also upload a .txt file with "
                     "your list. Bare usernames use the platform picked in the sidebar.").classes(
                "text-[13px] text-[#aaa7ae]")
            self.input = ui.input(placeholder="@dyvo, @kvitka.ua, https://www.threads.com/@ukr.brand …").props(
                "outlined dense dark color=accent").classes("w-full").on("keydown.enter", self.add_from_input)
            with self.input.add_slot("prepend"):
                ui.icon("person_outline", size="18px")
            with self.input.add_slot("append"):
                ui.button("Add", on_click=self.add_from_input).props("flat dense no-caps text-color=grey-3")
            self.account_list()
            with ui.row().classes("w-full items-center gap-3"):
                upload = ui.upload(auto_upload=True, on_upload=self.upload_txt).props('accept=".txt"').classes(
                    "hidden")
                btn("Upload .txt", "upload_file", "secondary", lambda: upload.run_method("pickFiles"))
                btn("Check database", "storage", "secondary", lambda: self.recheck_accounts(notify=True))
                ui.space()
                btn("Clear", "delete_outline", "ghost", self.clear_accounts)
        return exp

    @ui.refreshable_method
    def account_list(self):
        in_db = sum(1 for a in self.accounts if a.get("in_db"))
        checked = all("in_db" in a for a in self.accounts)
        self.cap1.set_text("empty" if not self.accounts else
                           f"{len(self.accounts)} profiles ({in_db} already in DB)" if checked else
                           f"{len(self.accounts)} profiles · checking database…")
        if not self.accounts:
            return
        with ui.column().classes("w-full gap-1.5"):
            for acc in self.accounts:
                tone, label, posts = self.account_status(acc)
                with ui.row().classes("w-full items-center gap-3 px-3 py-2 bg-[#302a37] no-wrap"):
                    ui.label(f"@{acc['username']}").classes("flex-1 text-base font-medium truncate")
                    platform_tag(acc["platform"])
                    ui.label(posts).classes("text-[13px] text-[#aaa7ae] whitespace-nowrap")
                    badge(label, tone)
                    ui.button(icon="close", on_click=lambda a=acc: self.remove_account(a)).props(
                        "flat dense round size=sm").classes("text-[#d5d3d6]")

    def account_status(self, acc: dict) -> tuple[str, str, str]:
        live = service.job_account_state(acc["platform"], acc["username"])
        if live:
            if live["state"] == "running":
                job = service.JOB
                return "info", f"{job.current}/{job.total}" if job.total else "RUNNING", "scraping…"
            if live["state"] != "queued":
                tone, label = ACCOUNT_STATES.get(live["state"], ("neutral", live["state"].upper()))
                return tone, label, f"{live['posts']:,} posts"
            return "info", "QUEUED", "queued"
        if acc.get("in_db"):
            return "positive", "IN DB", f"{acc.get('stored_posts', 0):,} posts"
        result = acc.get("result") or {}
        if result.get("state") in ("error", "empty", "limited"):
            tone, label = ACCOUNT_STATES[result["state"]]
            return tone, label, "—"
        return "info", "NEW", "new"

    def save_queue(self):
        service.STATE["queue"] = [{"platform": a["platform"], "username": a["username"]} for a in self.accounts]
        service.save_state()

    async def add_text(self, text: str):
        new = service.parse_accounts(text, self.platform)
        known = {service.key_of(a["platform"], a["username"]) for a in self.accounts}
        new = [a for a in new if service.key_of(a["platform"], a["username"]) not in known]
        if not new:
            ui.notify("No new usernames found.", type="warning")
            return
        self.accounts.extend(new)
        self.save_queue()
        await self.recheck_accounts(notify=False)

    async def add_from_input(self):
        text = self.input.value
        if text and text.strip():
            self.input.set_value("")
            await self.add_text(text)

    async def upload_txt(self, e):
        try:
            text = await e.file.text("utf-8-sig")
        except UnicodeDecodeError:
            text = (await e.file.read()).decode("cp1251", errors="replace")
        await self.add_text(text)

    async def recheck_accounts(self, notify: bool):
        if self.accounts:
            checked = await run.io_bound(service.check_accounts, self.accounts)
            self.accounts = checked
        self.account_list.refresh()
        if notify:
            in_db = sum(1 for a in self.accounts if a.get("in_db"))
            ui.notify(f"{in_db} of {len(self.accounts)} profiles are already in the database.", type="info")

    def remove_account(self, acc: dict):
        self.accounts = [a for a in self.accounts if a is not acc]
        self.save_queue()
        self.account_list.refresh()

    def clear_accounts(self):
        self.accounts = []
        self.save_queue()
        self.account_list.refresh()

    def new_scrape(self):
        self.step1.set_value(True)
        self.input.run_method("focus")
        ui.run_javascript(f'getHtmlElement({self.step1.id}).scrollIntoView({{behavior: "smooth"}})')

    # ------------------------------------------------------------------ step 2: scraping
    def build_step2(self, expanded: bool):
        opts = service.STATE["options"]
        exp, self.cap2, body = self.step_panel(2, "Scraping", expanded)
        with body:
            with ui.row().classes("w-full gap-8 no-wrap items-start"):
                with ui.column().classes("gap-2"):
                    label_caps("What to collect")
                    self.opt_mode = ui.radio({"all": "Posts & comments", "posts": "Posts only",
                                              "profile": "Profile only"}, value=opts["mode"]).props("color=accent")
                with ui.column().classes("flex-1 gap-2.5"):
                    label_caps("Limits")
                    self.opt_posts = ui.number("Posts per profile (0 = all)", value=opts["max_posts"], min=0,
                                               step=10, precision=0).props("outlined dense dark color=accent").classes(
                        "w-full")
                    self.opt_comments = ui.number("Comments per post", value=opts["comments_per_post"], min=1,
                                                  max=5000, step=10, precision=0).props(
                        "outlined dense dark color=accent").classes("w-full")
                    self.opt_comments.bind_visibility_from(self.opt_mode, "value", lambda v: v == "all")
            with ui.column().classes("gap-0"):
                self.opt_skip = ui.switch("Skip profiles already in DB (use the saved copy, no requests)",
                                          value=opts["skip_in_db"]).props("color=accent")
                self.opt_photos = ui.checkbox("Save photos for report", value=opts["save_photos"]).props(
                    "color=accent")
                self.opt_videos = ui.switch("Also download full videos (large, slow)",
                                            value=opts["save_videos"]).props("color=accent")
                self.opt_videos.bind_visibility_from(self.opt_photos, "value")

            with ui.column().classes("w-full gap-2 p-3.5 rounded bg-[#332d3b]"):
                with ui.row().classes("w-full justify-between no-wrap gap-4"):
                    self.progress_text = ui.label("Idle. Add usernames in step 1 and press Start.").classes(
                        "text-[13px] truncate")
                    self.time_text = ui.label("").classes("text-[13px] text-[#a6b7c0] whitespace-nowrap")
                self.progress = ui.linear_progress(0, show_value=False, size="20px", color="accent").props(
                    "square track-color=dark instant-feedback")
                self.note = ui.label("").classes("text-xs text-[#f5cd6b]")
                self.note.set_visibility(False)

            with ui.row().classes("gap-3"):
                self.start_btn = btn("Start scraping", "play_arrow", "primary", self.start_scrape)
                self.pause_btn = btn("Pause", "pause", "secondary", self.toggle_pause)
                self.stop_btn = btn("Stop", "close", "danger", self.stop_scrape)
            with ui.expansion("Parser log", icon="terminal").classes("w-full rounded bg-[#201c25]").props(
                    "dense"):
                self.log = ui.log(max_lines=600).classes("w-full h-64 text-xs bg-[#201c25] text-[#aaa7ae]")
        self.update_job_ui()
        return exp

    def options(self) -> dict:
        return {"mode": self.opt_mode.value, "max_posts": int(self.opt_posts.value or 0),
                "comments_per_post": int(self.opt_comments.value or 50), "skip_in_db": bool(self.opt_skip.value),
                "save_photos": bool(self.opt_photos.value), "save_videos": bool(self.opt_videos.value)}

    async def start_scrape(self, accounts: list[dict] | None = None):
        accounts = accounts or [{"platform": a["platform"], "username": a["username"]} for a in self.accounts]
        if not accounts:
            ui.notify("Add at least one username in step 1.", type="warning")
            return
        if not await confirm_scrape_without_login(accounts):
            return
        try:
            service.start_scrape(accounts, self.options())
        except RuntimeError as e:
            ui.notify(str(e), type="warning")
            return
        self.job_seen_active = True
        self.step2.set_value(True)
        ui.notify(f"Scraping {len(accounts)} profile(s)…", type="info")
        self.update_job_ui()
        self.account_list.refresh()

    def toggle_pause(self):
        job = service.JOB
        if not job or not job.active:
            return
        job.resume() if job.status == "paused" or job._pause.is_set() else job.pause()
        self.update_job_ui()

    def stop_scrape(self):
        if service.JOB and service.JOB.active:
            service.JOB.stop()
            ui.notify("Stopping after the current post. Everything collected so far is saved.", type="warning")

    def update_job_ui(self):
        job = service.JOB
        active = bool(job and job.active)
        for el in (self.opt_mode, self.opt_posts, self.opt_comments, self.opt_skip, self.opt_photos, self.opt_videos):
            el.set_enabled(not active)
        self.start_btn.set_enabled(not active)
        self.start_btn.set_text("Scraping…" if active else "Start scraping")
        self.pause_btn.set_enabled(active)
        self.stop_btn.set_enabled(active)
        if not job:
            self.cap2.set_text("idle")
            return
        n = len(job.accounts)
        if active:
            acc = job.accounts[job.index]
            paused = job._pause.is_set()
            self.pause_btn.set_text("Resume" if paused else "Pause")
            self.pause_btn.props(f"icon={'play_arrow' if paused else 'pause'}")
            where = f"@{acc['username']} ({job.index + 1}/{n})"
            if job.total:
                text = f"Collecting post {job.current} of {job.total} · {where}"
                self.cap2.set_text(f"scraping · {job.current} of {job.total}")
                self.progress.set_value(min(1.0, job.current / job.total))
            else:
                text = f"Connecting · {where}"
                self.cap2.set_text(f"scraping · profile {job.index + 1} of {n}")
                self.progress.set_value(job.index / n)
            if paused:
                text = "Paused · " + text
            eta = job.eta_seconds()
            self.time_text.set_text(f"{service.clock(datetime.now().timestamp() - job.started)} elapsed"
                                    + (f" · ~{service.clock(eta)} left" if eta is not None else ""))
            waiting = job.status == "waiting"
            self.progress.props(f"color={'warning' if waiting or paused else 'accent'}")
            self.note.set_text(job.note)
            self.note.set_visibility(waiting and bool(job.note))
        else:
            ok = sum(1 for a in job.accounts if a["state"] in ("done", "db"))
            posts = sum(a["posts"] for a in job.accounts)
            comments = sum(a["comments"] for a in job.accounts)
            stopped = job.status == "stopped"
            text = (f"{'Stopped' if stopped else 'Done'}: {ok} of {n} profiles · {posts:,} posts · "
                    f"{comments:,} comments")
            self.cap2.set_text(f"{'stopped' if stopped else 'done'} · {ok} of {n}")
            self.time_text.set_text(f"took {service.clock(job.finished - job.started)}")
            self.progress.set_value(1.0 if not stopped else self.progress.value)
            self.progress.props(f"color={'warning' if stopped else 'positive'}")
            self.pause_btn.set_text("Pause")
            self.note.set_visibility(False)
        self.progress_text.set_text(text)

    async def tick(self):
        lines, self.log_seq = service.LOG.since(self.log_seq)
        if lines:
            self.log.push("\n".join(lines))
        job = service.JOB
        if job and (job.active or self.job_seen_active):
            self.update_job_ui()
            self.account_list.refresh()
            if not job.active:  # the job has just finished
                self.job_seen_active = False
                ok = sum(1 for a in job.accounts if a["state"] in ("done", "db"))
                ui.notify(f"Scraping finished: {ok} of {len(job.accounts)} profiles collected.",
                          type="positive" if ok else "warning")
                await self.recheck_accounts(notify=False)
                await self.load_overview()
                await self.load_side()
        elif job and job.active:
            self.job_seen_active = True

    # ------------------------------------------------------------------ step 3: giveaway
    def build_step3(self, expanded: bool):
        exp, cap, body = self.step_panel(3, "Giveaway Picker", expanded)
        cap.set_text("FAIR DRAW")
        with body:
            self.ga_url = ui.input(placeholder="Giveaway post URL (instagram.com/p/… or threads.com/@user/post/…)"
                                   ).props("outlined dense dark color=accent").classes("w-full")
            with self.ga_url.add_slot("prepend"):
                ui.icon("link", size="18px")
            with ui.row().classes("w-full gap-10 no-wrap items-start"):
                with ui.column().classes("gap-1"):
                    label_caps("Rules")
                    with ui.row().classes("items-center gap-2 no-wrap"):
                        self.ga_word_on = ui.checkbox("Required word:", value=True).props("color=accent")
                        self.ga_word = ui.input(value="want").props("dense outlined dark color=accent").classes("w-32")
                    with ui.row().classes("items-center gap-2 no-wrap"):
                        self.ga_tags_on = ui.checkbox("At least", value=True).props("color=accent")
                        self.ga_tags = ui.number(value=2, min=1, max=20, precision=0).props(
                            "dense outlined dark color=accent").classes("w-20")
                        ui.label("friend tags")
                    with ui.checkbox("Follows account", value=False).props("disable color=accent"):
                        ui.tooltip("Coming soon: needs the follower list of the account")
                with ui.column().classes("gap-1"):
                    label_caps("Fairness")
                    self.ga_unique = ui.switch("1 entry per user", value=True).props("color=accent")
                    self.ga_bots = ui.switch("Filter suspected bots", value=True).props("color=accent")
            self.winner_box()
            with ui.row().classes("gap-3"):
                self.pick_btn = btn("Pick winner", "redeem", "primary", lambda: self.draw(again=False))
                self.again_btn = btn("Draw again", "refresh", "secondary", lambda: self.draw(again=True))
        return exp

    @ui.refreshable_method
    def winner_box(self):
        r = self.ga_result
        if not r:
            return
        with ui.row().classes("w-full items-center gap-3.5 px-4 py-3.5 rounded bg-[#332d3b] no-wrap"):
            with ui.column().classes("flex-1 gap-0.5 min-w-0"):
                if r["winner"]:
                    ui.label(f"@{r['winner']['author']}").classes("text-lg font-semibold")
                    ui.label(f"“{r['winner']['comment_text'][:160]}”").classes("text-[13px] text-[#d5d3d6] truncate")
                else:
                    ui.label("No comment matches the rules" if not r["entries"] else "Everyone has been drawn already"
                             ).classes("text-lg font-semibold")
                ui.label(f"From {r['entries']:,} entries ({r['comments']:,} comments, {r['source']}) · "
                         f"seed {r['seed']}").classes("text-[13px] text-[#aaa7ae]")
            if r["winner"]:
                badge("Winner", "positive")

    async def draw(self, again: bool):
        if not self.ga_url.value.strip():
            ui.notify("Paste the giveaway post URL first.", type="warning")
            return
        if again and self.ga_result and self.ga_result.get("winner"):
            self.ga_excluded.append(self.ga_result["winner"]["author"])
        elif not again:
            self.ga_excluded = []
        self.pick_btn.props("loading")
        try:
            self.ga_result = await run.io_bound(
                service.giveaway, self.ga_url.value,
                self.ga_word.value if self.ga_word_on.value else "",
                int(self.ga_tags.value or 0) if self.ga_tags_on.value else 0,
                bool(self.ga_unique.value), bool(self.ga_bots.value), self.ga_excluded)
        except Exception as e:
            ui.notify(str(e), type="negative", multi_line=True)
        finally:
            self.pick_btn.props(remove="loading")
        self.winner_box.refresh()
        self.side_tasks.refresh()

    # ------------------------------------------------------------------ steps 4-7 (future pages)
    def build_future_steps(self):
        for number, title, caption, target in ((4, "Text Analysis", "Frequency, lemmas, language", "/analysis"),
                                               (5, "BM25 Search", "Search collected comments", "/search"),
                                               (6, "Mention Graph", "Who tags whom", None),
                                               (7, "Word Report", "Photos, stats, insights", "/report")):
            go = (lambda t=target: ui.navigate.to(t)) if target else (lambda t=title: coming_soon(t))
            with ui.row().classes("w-full items-center gap-3.5 px-5 py-4 rounded bg-[#28232e] no-wrap "
                                  "cursor-pointer hover:bg-[#302a37]").on("click", go):
                with ui.column().classes("gap-0.5"):
                    ui.label(f"STEP {number}").classes("text-[13px] font-bold text-[#aaa7ae]")
                    ui.label(title).classes("text-lg font-semibold")
                ui.label(caption).classes("flex-1 text-right text-[13px] text-[#aaa7ae]")
                ui.icon("chevron_right", size="20px")

    # ------------------------------------------------------------------ side panel
    async def load_side(self):
        cur = service.STATE.get("current")
        self.detail = await run.io_bound(service.profile_detail, cur["platform"], cur["username"]) if cur else None
        self.analysis = None
        self.side.refresh()
        if self.detail:
            self.analysis = await run.io_bound(service.profile_analytics, cur["platform"], cur["username"])
            self.side.refresh()

    @ui.refreshable_method
    def side(self):
        d = self.detail
        with ui.column().classes("w-full gap-4"):
            with ui.row().classes("w-full items-center justify-between"):
                label_caps("Profile")
                if d:
                    badge(d["status"] if d["status"] not in ("DONE",) else "IN DB", d["status_tone"])
            if not d:
                ui.label("No profile yet. Scrape one in step 1 and it shows up here.").classes(
                    "text-[13px] text-[#aaa7ae]")
            else:
                with ui.column().classes("gap-1 w-full"):
                    with ui.row().classes("items-center gap-2"):
                        ui.label(f"@{d['username']}").classes("text-lg font-semibold")
                        platform_tag(d["platform"])
                    about = " · ".join(x for x in (d["full_name"], d["bio"]) if x)
                    ui.label(about[:140] or "—").classes("text-[13px] text-[#aaa7ae]")
                with ui.row().classes("w-full gap-2 no-wrap"):
                    for value, name in ((service.compact_number(d["followers"]), "Followers"),
                                        (f"{d['stored_posts']:,}", "Posts"), (f"{d['comments']:,}", "Comments")):
                        with ui.column().classes("flex-1 gap-0.5 px-3 py-2.5 bg-[#302a37]"):
                            ui.label(value).classes("text-lg leading-5")
                            ui.label(name).classes("text-[13px] text-[#aaa7ae]")
                a = self.analysis
                langs = " · ".join(f"{x['lang']} {x['percent']}%" for x in a["languages"][:3]) \
                    if a and a["languages"] else ("…" if a is None else "—")
                lemma = f"{a['lemmas'][0]['lemma']} · {a['lemmas'][0]['count']}" if a and a["lemmas"] else \
                    ("…" if a is None else "—")
                collected = datetime.fromisoformat(d["last_collected"]).strftime("%b %d, %H:%M") \
                    if d["last_collected"] else "—"
                with ui.column().classes("w-full gap-1.5 text-[13px]"):
                    for k, v in (("Last collected", collected), ("Run time", service.clock(d["run_time"])
                                 if d["run_time"] else "—"), ("Language", langs), ("Top lemma", lemma)):
                        with ui.row().classes("w-full justify-between"):
                            ui.label(k).classes("text-[#aaa7ae]")
                            ui.label(v)
                with ui.row().classes("gap-2.5"):
                    btn("Fetch new posts", "refresh", "secondary",
                        lambda: self.start_scrape([{"platform": d["platform"], "username": d["username"]}]))
                    btn("Open", "open_in_new", "ghost",
                        lambda: ui.navigate.to(profile_href(d["platform"], d["username"])))
        self.side_tasks()
        if service.LAST_DB_ONLINE is False:
            alert("PostgreSQL is offline", "Data stays in memory until you start it: "
                  "docker start instagram_postgres", "warning", "warning")
        else:
            alert("Tip", "Check usernames against your database first to save Instagram request limits.")

    @ui.refreshable_method
    def side_tasks(self):
        with ui.column().classes("w-full gap-1"):
            label_caps("Recent tasks")
            recent = service.STATE.get("recent") or []
            if not recent:
                ui.label("Nothing yet.").classes("text-[13px] text-[#aaa7ae]")
            for t in recent[:6]:
                icon = {"giveaway": "redeem", "file": "download"}.get(t["kind"],
                                                                     "check" if t["tone"] == "positive" else "play_arrow")
                row = ui.row().classes("w-full items-center gap-2.5 py-2 no-wrap")
                if t.get("path"):
                    row.classes("cursor-pointer").on("click", lambda p=t["path"]: service.open_path(p))
                with row:
                    ui.icon(icon, size="18px")
                    ui.label(t["title"]).classes("flex-1 text-[13px] truncate")
                    badge(t["badge"], t["tone"] if t["tone"] in TONES else "neutral")

    # ------------------------------------------------------------------ header actions
    async def word_report(self):
        cur = service.STATE.get("current")
        if not cur:
            ui.notify("Scrape a profile first, the report is built for the profile shown on the right.",
                      type="warning")
            return
        ui.notify(f"Building the Word report for @{cur['username']}…", type="info")
        try:
            files = await run.io_bound(service.export_report, cur["platform"], cur["username"], "2")
        except Exception as e:
            ui.notify(f"Export failed: {e}", type="negative", multi_line=True)
            return
        ui.notify(f"Saved {files[0]}" if files else "Nothing was exported.", type="positive", multi_line=True)
        self.side_tasks.refresh()
