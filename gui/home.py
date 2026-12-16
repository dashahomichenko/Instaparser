"""Home dashboard (Figma: "Home Dashboard"): stats, step 1 usernames, step 2 scraping, step 3 giveaway."""
import os
from datetime import datetime

from fastapi.responses import RedirectResponse
from nicegui import run, ui

from gui import service
from gui.layout import (TONES, alert, badge, btn, confirm_scrape_without_login, label_caps, notice, page_frame,
                        platform_tag, profile_href, stat_card)
from gui.profile_detail import EXPORT_FORMATS

# Bot checks for the giveaway (same keys as giveaway.BOT_CHECKS)
BOT_LABELS = {
    "digits": "5+ digits in a row in the username",
    "copies": "Same text from 3+ different accounts",
    "no_letters": "No letters at all (only emoji or @tags)",
    "links": "A link in the comment",
    "promo": "Ad phrases (earnings, crypto, “DM me”…)",
    "flood": "5+ comments from one author on the post",
}

ACCOUNT_STATES = {  # live job state -> badge
    "queued": ("info", "QUEUED"), "done": ("positive", "DONE"), "db": ("positive", "FROM DB"),
    "limited": ("warning", "RATE LIMIT"), "empty": ("negative", "NO DATA"), "error": ("negative", "ERROR"),
    "skipped": ("neutral", "SKIPPED"),
}


@ui.page("/", title="Instaparser")
def home_page(step: int = 0):
    if not service.SIGNIN_SHOWN:
        return RedirectResponse("/signin")  # every launch opens on the sign-in page first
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
                ui.label("Add usernames and start scraping.").classes("text-base text-[#aaa7ae] max-w-[500px]")
            with ui.row().classes("items-center gap-3 no-wrap"):
                self.db_badge = ui.row().classes("items-center")
                btn("Export report", "download", "secondary", self.export_report)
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
        self.st_profiles[1].set_text(f"IG {ig:,} · Threads {th:,}" if ov["db"] else "in memory only")
        self.st_posts[0].set_text(service.compact_number(ov["posts"]))
        self.st_comments[0].set_text(service.compact_number(ov["comments"]))
        last = ov["last_run"]
        if last:
            self.st_posts[1].set_text(f"+{last['posts_delta']:,} new last run" if last.get("posts_delta") is not None
                                      else f"{last['posts']:,} collected last run")
            self.st_comments[1].set_text(f"+{last['comments_delta']:,} last run"
                                         if last.get("comments_delta") is not None
                                         else f"{last['comments']:,} collected last run")
            self.st_run[0].set_text(service.clock(last["elapsed"]))
            n = last["accounts"]
            self.st_run[1].set_text(f"{n} {'profile' if n == 1 else 'profiles'}, "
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
            ui.label("Separate with commas or upload a .txt file.").classes("text-[13px] text-[#aaa7ae]")
            placeholder = "@silpoua, threads.com/@u24.gov.ua …" if self.platform == "threads" else "@dyvo, @kvitka.ua …"
            self.input = ui.input(placeholder=placeholder).props(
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
                btn("Sample data", "science", "ghost", self.sample_data)
                ui.space()
                btn("Clear", "delete_outline", "ghost", self.clear_accounts)
        return exp

    async def sample_data(self):
        """Figma dialog "Sample data": a made-up coffee shop profile, kept in memory only."""
        dialog = notice("Demo", "Try it with sample data?",
                        "Loads a made-up coffee shop profile with 2 posts and 4 comments, so you can try tables, "
                        "analysis and export without waiting.",
                        ["Nothing is requested from Instagram", "Sample data stays in memory only",
                         "Your database is not changed"],
                        [("Load sample data", "science", "primary", "load")], cancel="Cancel")
        if await dialog != "load":
            return
        r = await run.io_bound(service.load_sample_data)
        ui.notify(f"Sample profile @{r['username']} loaded.", type="positive")
        ui.navigate.to(profile_href(r["platform"], r["username"]))

    @ui.refreshable_method
    def account_list(self):
        in_db = sum(1 for a in self.accounts if a.get("in_db"))
        checked = all("in_db" in a for a in self.accounts)
        self.cap1.set_text("empty" if not self.accounts else
                           f"{len(self.accounts)} profiles · {in_db} in DB" if checked else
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
                    self.opt_posts = ui.number("Posts per profile, 0 = all", value=opts["max_posts"], min=0,
                                               step=10, precision=0).props("outlined dense dark color=accent").classes(
                        "w-full")
                    self.opt_comments = ui.number("Comments per post", value=opts["comments_per_post"], min=1,
                                                  max=5000, step=10, precision=0).props(
                        "outlined dense dark color=accent").classes("w-full")
                    self.opt_comments.bind_visibility_from(self.opt_mode, "value", lambda v: v == "all")
            with ui.column().classes("gap-0"):
                is_ig = self.platform != "threads"
                self.opt_skip = ui.switch("Skip profiles already in the database",
                                          value=opts["skip_in_db"]).props("color=accent")
                self.opt_photos = ui.checkbox("Save photos for report", value=opts["save_photos"]).props(
                    "color=accent")
                self.opt_photos.set_visibility(is_ig)
                self.opt_videos = ui.switch("Download videos too",
                                            value=opts["save_videos"]).props("color=accent")
                self.opt_videos.bind_visibility_from(self.opt_photos, "value", lambda v: is_ig and bool(v))

            with ui.column().classes("w-full gap-2 p-3.5 rounded bg-[#332d3b]"):
                with ui.row().classes("w-full justify-between no-wrap gap-4"):
                    self.progress_text = ui.label("Add usernames and press Start.").classes(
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
        ui.notify(f"Scraping {len(accounts)} profiles…", type="info")
        self.update_job_ui()
        self.account_list.refresh()

    def toggle_pause(self):
        job = service.JOB
        if not job or not job.active:
            return
        job.resume() if job.status == "paused" or job._pause.is_set() else job.pause()
        self.update_job_ui()

    def stop_scrape(self):
        if service.stop_scrape_and_clear_queue():
            self.accounts = []
            self.account_list.refresh()
            ui.notify("Stopped. The queue is cleared; what was collected is saved.", type="warning")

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
            self.ga_url = ui.input(placeholder="Giveaway post URL"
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
                    with ui.row().classes("items-center gap-2 no-wrap"):
                        self.ga_follow_on = ui.checkbox("Follows", value=False).props("color=accent")
                        self.ga_follow = ui.input(placeholder="@post author").props(
                            "dense outlined dark color=accent").classes("w-36")
                    self.ga_follow_on.tooltip("The winner has to follow this account. Needs Instagram sign-in.")
                    with ui.row().classes("items-center gap-2 no-wrap pt-1"):
                        ui.label("Winners").classes("pl-2")
                        self.ga_count = ui.number(value=1, min=1, max=50, precision=0).props(
                            "dense outlined dark color=accent").classes("w-20")
                        ui.label("Seed").classes("pl-2")
                        self.ga_seed = ui.input(placeholder="now").props("dense outlined dark color=accent").classes(
                            "w-36")
                    self.ga_seed.tooltip("The same seed and comments always give the same winners. Empty = date and time.")
                with ui.column().classes("gap-1"):
                    label_caps("Fairness")
                    self.ga_unique = ui.switch("1 entry per user", value=True).props("color=accent")
                    chosen = service.STATE.get("bot_checks")
                    chosen = set(BOT_LABELS) & set(chosen) if chosen is not None else {"digits", "copies"}
                    self.ga_bots = ui.switch("Filter suspected bots", value=service.STATE.get("filter_bots", True),
                                             on_change=self.save_bot_checks).props("color=accent")
                    with ui.column().classes("gap-0 pl-9") as self.ga_bot_box:
                        ui.label("Count as a bot if:").classes("text-[13px] text-[#aaa7ae]")
                        self.ga_bot_checks = {
                            key: ui.checkbox(label, value=key in chosen, on_change=self.save_bot_checks).props(
                                "dense color=accent").classes("text-[13px]")
                            for key, label in BOT_LABELS.items()}
                    self.ga_bot_box.bind_visibility_from(self.ga_bots, "value")
            self.winner_box()
            with ui.row().classes("gap-3"):
                self.pick_btn = btn("Pick winners", "redeem", "primary", lambda: self.draw(again=False))
                self.again_btn = btn("Reserve winner", "person_add", "secondary", lambda: self.draw(again=True))
                self.again_btn.tooltip("One more winner, e.g. if someone doesn't answer")
                btn("Save to Excel", "download", "secondary", self.save_giveaway)
        return exp

    def bot_filter(self) -> list[str]:
        return [k for k, box in self.ga_bot_checks.items() if box.value] if self.ga_bots.value else []

    async def save_giveaway(self):
        if not (self.ga_result and self.ga_result.get("winners")):
            ui.notify("Pick the winners first.", type="warning")
            return
        try:
            path = await run.io_bound(service.save_giveaway, self.ga_result)
        except Exception as e:
            ui.notify(f"Could not save: {e}", type="negative", multi_line=True)
            return
        ui.notify(f"Saved {path}", type="positive", multi_line=True)
        self.side_tasks.refresh()
        service.open_path(path)

    def save_bot_checks(self):
        service.STATE["filter_bots"] = bool(self.ga_bots.value)
        service.STATE["bot_checks"] = [k for k, box in self.ga_bot_checks.items() if box.value]
        service.save_state()

    @ui.refreshable_method
    def winner_box(self):
        r = self.ga_result
        if not r:
            return
        with ui.row().classes("w-full items-center gap-3.5 px-4 py-3.5 rounded bg-[#332d3b] no-wrap"):
            with ui.column().classes("flex-1 gap-0.5 min-w-0"):
                skipped = r.get("not_following") or []
                winners = r.get("winners") or []
                for i, w in enumerate(winners, 1):
                    with ui.row().classes("w-full gap-2 items-baseline no-wrap"):
                        if len(winners) > 1:
                            ui.label(f"{i}.").classes("text-[13px] text-[#aaa7ae] w-5 shrink-0")
                        ui.label(f"@{w['author']}").classes("text-lg font-semibold shrink-0")
                        ui.label(f"“{w['comment_text'][:160]}”").classes("text-[13px] text-[#d5d3d6] truncate")
                if not winners:
                    ui.label("No comment matches the rules" if not r["entries"] else
                             f"{len(skipped)} drawn people don't follow @{r['must_follow']}" if skipped else
                             "Everyone has been drawn already").classes("text-lg font-semibold")
                ui.label(f"{r['entries']:,} entries · seed {r['seed']}").classes("text-[13px] text-[#aaa7ae]")
                if r.get("must_follow"):
                    ui.label(f"Follows @{r['must_follow']}" + (f" · skipped {len(skipped)} who don't" if skipped else "")
                             ).classes("text-[13px] text-[#aaa7ae]")
                bots = r.get("bots") or {}
                if bots:
                    detail = ", ".join(f"{BOT_LABELS[k].lower()}: {n}" for k, n in
                                       sorted(bots.items(), key=lambda kv: -kv[1]) if k in BOT_LABELS)
                    ui.label(f"Filtered as bots: {sum(bots.values()):,} ({detail})").classes(
                        "text-[13px] text-[#aaa7ae]")
            if r.get("winners"):
                badge("Winners" if len(r["winners"]) > 1 else "Winner", "positive")

    async def draw(self, again: bool):
        if not self.ga_url.value.strip():
            ui.notify("Paste the giveaway post URL first.", type="warning")
            return
        old = self.ga_result if again else None
        if again and not (old and old.get("winners")):
            ui.notify("Pick the winners first.", type="warning")
            return
        if not again:
            self.ga_excluded = []
        exclude = self.ga_excluded + ([w["author"] for w in old["winners"]] if old else [])
        # a reserve winner uses its own seed made from the first one, so it can be checked too
        seed = f"{old['seed']}/reserve {len(old['winners'])}" if old else (self.ga_seed.value or "")
        self.pick_btn.props("loading")
        try:
            r = await run.io_bound(
                service.giveaway, self.ga_url.value,
                self.ga_word.value if self.ga_word_on.value else "",
                int(self.ga_tags.value or 0) if self.ga_tags_on.value else 0,
                bool(self.ga_unique.value), self.bot_filter(), exclude,
                must_follow=(self.ga_follow.value or "") if self.ga_follow_on.value else None,
                count=1 if old else int(self.ga_count.value or 1), seed=seed)
            self.ga_excluded.extend(r.get("not_following") or [])
            if old:
                if not r["winners"]:
                    ui.notify("Nobody else can win: everyone who entered has been drawn.", type="info")
                r = {**old, "winners": old["winners"] + r["winners"],
                     "not_following": old.get("not_following", []) + r.get("not_following", [])}
            self.ga_result = r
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
                                               (6, "Mention Graph", "Who tags whom", "/mentions"),
                                               (7, "Reports", "Excel + CSV, Word or PDF", "/report")):
            with ui.row().classes("w-full items-center gap-3.5 px-5 py-4 rounded bg-[#28232e] no-wrap "
                                  "cursor-pointer hover:bg-[#302a37]").on("click", lambda t=target: ui.navigate.to(t)):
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
                ui.label("No profile open. Pick one in Profiles.").classes("text-[13px] text-[#aaa7ae]")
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
                rows = [("Language", langs), ("Top lemma", lemma)]
                if d["run_time"]:  # profiles collected before the app kept a run history have no run to show
                    rows.insert(0, ("Run time", service.clock(d["run_time"])))
                if d["last_collected"]:
                    rows.insert(0, ("Last collected",
                                    datetime.fromisoformat(d["last_collected"]).strftime("%b %d, %H:%M")))
                with ui.column().classes("w-full gap-1.5 text-[13px]"):
                    for k, v in rows:
                        with ui.row().classes("w-full justify-between"):
                            ui.label(k).classes("text-[#aaa7ae]")
                            ui.label(v)
                with ui.row().classes("gap-2.5"):
                    fetch = btn("Fetch new posts", "refresh", "secondary",
                                lambda: self.start_scrape([{"platform": d["platform"], "username": d["username"]}]))
                    if d.get("sample"):
                        fetch.disable()
                    btn("Open", "open_in_new", "ghost",
                        lambda: ui.navigate.to(profile_href(d["platform"], d["username"])))
        self.side_tasks()
        if service.LAST_DB_ONLINE is False:
            alert("PostgreSQL is offline", "Nothing is saved until the database is on.", "warning", "warning")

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
    async def export_report(self):
        cur = service.STATE.get("current")
        listed = [{"platform": a["platform"], "username": a["username"]} for a in self.accounts]
        if not cur and not listed:
            ui.notify("Add profiles in step 1 and scrape them first.", type="warning")
            return
        scopes = {}
        if listed:
            scopes["list"] = f"All {len(listed)} profile{'s' if len(listed) != 1 else ''} from step 1"
        if cur:
            scopes["current"] = f"Only @{cur['username']}"
        with ui.dialog() as dialog, ui.card().classes("w-[500px] gap-4 p-6 bg-[#28232e]"):
            ui.label("Export reports").classes("text-[22px] font-semibold")
            label_caps("Profiles")
            scope = ui.radio(scopes, value=next(iter(scopes))).props("color=accent")
            label_caps("Format")
            fmt = ui.radio(EXPORT_FORMATS, value=service.STATE.get("export_fmt") or "2").props("color=accent")
            limit = ui.number("Posts per profile, 0 = all",
                              value=service.STATE.get("export_max_posts", 50), min=0, step=10, precision=0).props(
                "outlined dense dark color=accent").classes("w-full")
            folder = ui.input("Folder", value=service.STATE.get("export_folder") or service.EXPORT_DIR).props(
                "outlined dark color=accent").classes("w-full")
            with folder.add_slot("prepend"):
                ui.icon("folder_open", size="18px")
            with ui.row().classes("w-full justify-end gap-3"):
                btn("Cancel", "close", "ghost", lambda: dialog.submit(None))
                btn("Export", "download", "primary", lambda: dialog.submit(
                    (scope.value, fmt.value, int(limit.value or 0), (folder.value or "").strip() or service.EXPORT_DIR)))
        choice = await dialog
        if not choice:
            return
        scope_value, fmt_value, max_posts, target = choice
        service.STATE.update(export_fmt=fmt_value, export_folder=target, export_max_posts=max_posts)
        service.save_state()
        targets = listed if scope_value == "list" else [cur]

        note = ui.notification(f"Exporting {len(targets)} profiles…",
                               spinner=True, timeout=None, type="ongoing", multi_line=True)
        saved, failed = [], []
        for n, acc in enumerate(targets, 1):
            note.message = f"Exporting @{acc['username']} · {n} of {len(targets)}…"
            try:
                saved += await run.io_bound(service.export_report, acc["platform"], acc["username"], fmt_value,
                                            target, max_posts or None)
            except Exception:
                failed.append(f"@{acc['username']}")
        note.dismiss()
        folder_path = os.path.abspath(target)
        done = len(targets) - len(failed)
        ui.notify(f"Exported {done} of {len(targets)} profiles to {folder_path}"
                  + (f". Not exported: {', '.join(failed)}" if failed else ""),
                  type="positive" if not failed else "warning", multi_line=True, timeout=15000)
        if saved:
            service.open_path(folder_path)
        self.side_tasks.refresh()
