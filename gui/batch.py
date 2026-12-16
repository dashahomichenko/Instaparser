"""Batch mode (Figma: "Batch Mode"): many accounts in one queue, exported one by one, resumable."""
import os
import time

from nicegui import run, ui

from gui import service
from gui.layout import (C, badge, btn, confirm_scrape_without_login, label_caps, notice, page_frame, page_header,
                        platform_tag)

FORMATS = {"1": "Excel + CSV", "2": "Word .docx", "3": "PDF", "0": "Database only"}
DEFAULTS = {"max_posts": 50, "comments_per_post": 50, "save_photos": True, "save_videos": False,
            "export_fmt": "2", "export_folder": service.EXPORT_DIR, "skip_done": True}
STATES = {
    "queued": ("info", "QUEUED"), "done": ("positive", "DONE"), "db": ("positive", "FROM DB"),
    "limited": ("warning", "RATE LIMIT"), "empty": ("negative", "NO DATA"), "error": ("negative", "ERROR"),
    "skipped": ("neutral", "SKIPPED"),
}
RETRY_STATES = ("error", "empty", "limited")


def duration(seconds: float | None) -> str:
    s = int(seconds or 0)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60:02d}s"
    return f"{s // 3600}h {s % 3600 // 60:02d}m"


@ui.page("/batch", title="Instaparser · Batch mode")
def batch_page():
    with page_frame("Batch Mode"):
        BatchView()


class BatchView:
    def __init__(self):
        self.opts = {**DEFAULTS, **(service.STATE.get("batch_options") or {})}
        self.queue: list[dict] = [dict(a) for a in service.STATE.get("queue") or []]
        self.log_seq = 0
        self.job_seen_active = bool(service.JOB and service.JOB.active)
        self.auth = None

        right = page_header("Collection / Batch mode", "Several accounts in a row",
                            "Accounts already done are remembered between runs.")
        with right:
            self.auth_box = ui.column().classes("items-end gap-2.5")
        with ui.row().classes("w-full gap-6 no-wrap items-start"):
            with ui.column().classes("w-[430px] shrink-0 gap-5 p-6 rounded bg-[#28232e]"):
                self.build_settings()
            with ui.column().classes("flex-1 min-w-0 gap-5"):
                with ui.column().classes("w-full rounded bg-[#28232e] gap-0"):
                    self.queue_panel()
                with ui.column().classes("w-full rounded gap-2 px-5 py-4").style(
                        f"background:#1f2526; border:1px solid {C['line']}"):
                    with ui.row().classes("w-full justify-between"):
                        label_caps("Live log")
                        ui.label("parser output").classes("text-[13px] font-bold uppercase text-[#aaa7ae]")
                    self.log = ui.log(max_lines=400).classes("w-full h-56 text-xs bg-transparent text-[#aaa7ae]")
                self.files_panel()
        ui.timer(0.05, self.load, once=True)
        ui.timer(1.0, self.tick)

    # ------------------------------------------------------------------ header
    async def load(self):
        lines, self.log_seq = service.LOG.since(0)
        if lines:
            self.log.push("\n".join(lines[-200:]))
        self.auth = await run.io_bound(service.auth_status)
        self.auth_box.clear()
        with self.auth_box:
            ig, th = self.auth["instagram"], self.auth["threads"]
            with ui.row().classes("gap-2"):
                if ig["logged_in"]:
                    badge(f"IG: cookies @{ig['username']}" if ig.get("username") else "IG: cookies", "positive")
                else:
                    badge("IG: anonymous", "warning")
                badge("Threads: signed in" if th["logged_in"] else "Threads: signed out",
                      "positive" if th["logged_in"] else "neutral")
            if not th["logged_in"]:
                btn("Sign in to Threads", "person_outline", "secondary", lambda: ui.navigate.to("/signin"))
            elif not ig["logged_in"]:
                btn("Sign in to Instagram", "person_outline", "secondary", lambda: ui.navigate.to("/signin"))
        self.update_skip()

    # ------------------------------------------------------------------ settings column
    def build_settings(self):
        o = self.opts
        with ui.column().classes("w-full gap-2.5"):
            label_caps("1 · Accounts")
            self.input = ui.input(placeholder="dyvo, kvitka.ua, threads.com/@ukr.brand").props(
                "outlined dark color=accent").classes("w-full").on("keydown.enter", self.add_from_input)
            with self.input.add_slot("prepend"):
                ui.icon("person_outline", size="18px")
            with self.input.add_slot("append"):
                ui.button("Add", on_click=self.add_from_input).props("flat dense no-caps text-color=grey-3")
            ui.label("Separate with commas or upload a .txt file.").classes("text-[13px] text-[#aaa7ae]")
            upload = ui.upload(auto_upload=True, on_upload=self.upload_txt).props('accept=".txt"').classes("hidden")
            btn("Choose .txt file", "upload_file", "secondary", lambda: upload.run_method("pickFiles")).classes(
                "self-start")
        with ui.column().classes("w-full gap-2.5"):
            label_caps("2 · Limits")
            self.max_posts = ui.number("Posts per account, 0 = all", value=o["max_posts"], min=0, step=10,
                                       precision=0).props("outlined dark color=accent").classes("w-full")
            self.comments = ui.number("Comments per post", value=o["comments_per_post"], min=1,
                                      max=5000, step=10, precision=0).props("outlined dark color=accent").classes(
                "w-full")
            is_ig = service.STATE["platform"] != "threads"
            self.photos = ui.switch("Download avatars and post photos", value=o["save_photos"]).props("color=accent")
            self.photos.set_visibility(is_ig)
            self.videos = ui.switch("Download videos too", value=o["save_videos"]).props("color=accent")
            self.videos.bind_visibility_from(self.photos, "value", lambda v: is_ig and bool(v))
        with ui.column().classes("w-full gap-2.5"):
            label_caps("3 · Export for each account")
            self.fmt = ui.radio(FORMATS, value=o["export_fmt"], on_change=self.update_skip).props(
                "inline color=accent").classes("gap-x-4")
            self.folder = ui.input("Folder", value=o["export_folder"]).props("outlined dark color=accent").classes(
                "w-full")
            with self.folder.add_slot("prepend"):
                ui.icon("folder_open", size="18px")
            self.folder.bind_visibility_from(self.fmt, "value", lambda v: v != "0")
        self.skip = ui.switch("Skip previously processed accounts", value=o["skip_done"]).props("color=accent")
        self.skip.set_visibility(False)
        self.start_btn = btn("Start batch", "play_arrow", "primary", self.start).classes("w-full")

    def options(self) -> dict:
        return {"max_posts": int(self.max_posts.value or 0), "comments_per_post": int(self.comments.value or 50),
                "save_photos": bool(self.photos.value), "save_videos": bool(self.videos.value),
                "export_fmt": self.fmt.value, "export_folder": (self.folder.value or "").strip() or service.EXPORT_DIR,
                "skip_done": bool(self.skip.value)}

    def update_skip(self):
        prev = service.batch_previously_done(self.queue, self.fmt.value) if self.queue else set()
        self.previous = prev
        self.skip.set_text(f"Skip {len(prev)} account{'s' if len(prev) != 1 else ''} done before")
        self.skip.set_visibility(bool(prev))
        if not self.showing_job():
            self.queue_panel.refresh()

    # ------------------------------------------------------------------ queue editing
    def save_queue(self):
        service.STATE["queue"] = [{"platform": a["platform"], "username": a["username"]} for a in self.queue]
        service.save_state()
        self.update_skip()

    def add_text(self, text: str):
        new = service.parse_accounts(text, service.STATE["platform"])
        known = {service.key_of(a["platform"], a["username"]) for a in self.queue}
        new = [a for a in new if service.key_of(a["platform"], a["username"]) not in known]
        if not new:
            ui.notify("No new usernames found.", type="warning")
            return
        self.queue.extend(new)
        self.save_queue()

    def add_from_input(self):
        if (self.input.value or "").strip():
            text = self.input.value
            self.input.set_value("")
            self.add_text(text)

    async def upload_txt(self, e):
        try:
            text = await e.file.text("utf-8-sig")
        except UnicodeDecodeError:
            text = (await e.file.read()).decode("cp1251", errors="replace")
        self.add_text(text)

    def remove(self, acc: dict):
        self.queue = [a for a in self.queue if a is not acc]
        self.save_queue()

    def clear(self):
        self.queue = []
        self.save_queue()

    # ------------------------------------------------------------------ run
    def showing_job(self) -> bool:
        job = service.JOB
        return bool(job and (job.active or job.options.get("batch")))

    async def start(self, accounts: list[dict] | None = None, skip_previous: bool | None = None):
        accounts = accounts or [{"platform": a["platform"], "username": a["username"]} for a in self.queue]
        if not accounts:
            ui.notify("Add at least one account first.", type="warning")
            return
        if not await confirm_scrape_without_login(accounts):
            return
        if not await self.instagram_precheck(accounts):
            return
        o = self.options()
        if o["export_fmt"] != "0":
            try:
                os.makedirs(o["export_folder"], exist_ok=True)
            except OSError as e:
                ui.notify(f"Can't use that folder: {e}", type="negative")
                return
        service.STATE["batch_options"] = o
        service.save_state()
        skip = o["skip_done"] if skip_previous is None else skip_previous
        prev = service.batch_previously_done(accounts, o["export_fmt"]) if skip else set()
        job_accounts = [{**a, "state": "skipped", "message": "done before"}
                        if service.key_of(a["platform"], a["username"]) in prev else a for a in accounts]
        if all(a.get("state") == "skipped" for a in job_accounts) and (
                o["export_fmt"] == "0" or all(service.export_in_folder(a, o["export_fmt"], o["export_folder"])
                                              for a in job_accounts)):
            ui.notify("All these accounts are done already. Turn off the switch to scrape them again.",
                      type="warning", multi_line=True)
            return
        try:
            service.start_scrape(job_accounts, {
                "mode": "all", "max_posts": o["max_posts"], "comments_per_post": o["comments_per_post"],
                "save_photos": o["save_photos"], "save_videos": o["save_videos"], "skip_in_db": False,
                "batch": True, "export_fmt": o["export_fmt"], "export_folder": o["export_folder"]}, remember=False)
        except RuntimeError as e:
            ui.notify(str(e), type="warning")
            return
        self.job_seen_active = True
        ui.notify(f"Batch started: {sum(a.get('state') != 'skipped' for a in job_accounts)} accounts.", type="info")
        self.queue_panel.refresh()
        self.files_panel.refresh()

    async def instagram_precheck(self, accounts: list[dict]) -> bool:
        """Figma dialog "Batch pre-check": one request to see if Instagram accepts the session."""
        if not any(a["platform"] == "instagram" for a in accounts):
            return True
        try:
            check = await run.io_bound(service.check_instagram_session)
        except Exception as e:
            check = {"block": None, "reply": str(e)}
        if not check:
            return True
        dialog = notice("Session not confirmed", "Run the batch anyway?",
                        "Instagram did not accept the session check. Starting now may only make the block longer.",
                        [f"Instagram reply: {check['reply']}", f"{len(accounts)} accounts are waiting in the queue",
                         "Saved profiles export from the database either way"],
                        [("Sign in again", "person_outline", "secondary", "signin"),
                         ("Run anyway", "play_arrow", "primary", "run")], cancel="Cancel")
        answer = await dialog
        if answer == "signin":
            ui.navigate.to("/signin")
        return answer == "run"

    def stop(self):
        if service.stop_scrape_and_clear_queue():
            self.queue = []
            ui.notify("Stopped. The queue is cleared; what was collected is saved.", type="warning")

    async def retry_failed(self):
        job = service.JOB
        failed = [{"platform": a["platform"], "username": a["username"]} for a in (job.accounts if job else [])
                  if a["state"] in RETRY_STATES or (a["state"] == "skipped" and "earlier" not in a["message"])]
        if not failed:
            ui.notify("Nothing to retry.", type="info")
            return
        await self.start(failed, skip_previous=False)

    async def tick(self):
        lines, self.log_seq = service.LOG.since(self.log_seq)
        if lines:
            self.log.push("\n".join(lines))
        job = service.JOB
        if job and (job.active or self.job_seen_active):
            self.queue_panel.refresh()
            self.files_panel.refresh()
            if not job.active:
                self.job_seen_active = False
                ok = sum(1 for a in job.accounts if a["state"] in ("done", "db"))
                ui.notify(f"Batch finished: {ok} of {len(job.accounts)} accounts.", type="positive" if ok else "warning")
        elif job and job.active:
            self.job_seen_active = True

    # ------------------------------------------------------------------ queue panel
    @ui.refreshable_method
    def queue_panel(self):
        job = service.JOB if self.showing_job() else None
        rows = job.accounts if job else [
            {**a, "state": "skipped" if service.key_of(a["platform"], a["username"]) in getattr(self, "previous", set())
             else "queued", "message": "done before", "posts": 0, "comments": 0}
            for a in self.queue]
        n = len(rows)
        with ui.column().classes("w-full gap-3 px-5 py-5").style(f"border-bottom:1px solid {C['line']}"):
            with ui.row().classes("w-full items-start justify-between no-wrap"):
                with ui.column().classes("gap-0.5"):
                    label_caps("Queue")
                    if job and job.active:
                        title = f"Account {job.index + 1} of {n}"
                    elif job:
                        ok = sum(1 for a in rows if a["state"] in ("done", "db"))
                        title = f"{'Stopped' if job.status == 'stopped' else 'Finished'} · {ok} of {n} done"
                    else:
                        title = f"{n} account{'s' if n != 1 else ''} ready" if n else "Empty"
                    ui.label(title).classes("text-lg font-semibold")
                if job:
                    with ui.column().classes("items-end gap-0"):
                        end = job.finished or time.time()
                        ui.label(duration(end - job.started)).classes("text-[32px] leading-10")
                        left = self.eta(job) if job.active else None
                        ui.label("elapsed" + (f" · ~{duration(left)} left" if left else "")).classes(
                            "text-[13px] text-[#aaa7ae]")
            value = self.overall(job, rows)
            ui.linear_progress(value, show_value=False, size="20px",
                               color="positive" if job and not job.active else "accent").props(
                "square track-color=dark instant-feedback")
        if not rows:
            ui.label("Add accounts on the left, or upload a .txt file.").classes("px-5 py-6 text-[#aaa7ae]")
        for i, acc in enumerate(rows):
            self.queue_row(i, acc, job)
        with ui.row().classes("w-full items-center gap-3 px-5 py-4"):
            if job and job.active:
                btn("Stop", "close", "danger", self.stop)
            else:
                retry = btn("Retry failed", "refresh", "secondary", self.retry_failed)
                retry.set_enabled(bool(job and any(a["state"] in RETRY_STATES for a in job.accounts)))
                if not job and rows:
                    btn("Clear", "delete_outline", "ghost", self.clear)
                if job:
                    btn("New batch", "add", "ghost", self.new_batch)
            ui.space()
            ui.label("Progress saves automatically").classes("text-[13px] font-bold uppercase text-[#aaa7ae]")
        self.start_btn.set_enabled(not (service.JOB and service.JOB.active))

    def new_batch(self):
        service.JOB.options["batch"] = False  # show the editable queue again
        self.queue_panel.refresh()
        self.files_panel.refresh()

    @staticmethod
    def overall(job, rows) -> float:
        if not job:
            return 0.0
        todo = [a for a in rows if not (a["state"] == "skipped" and "earlier" in a["message"])] or rows
        finished = sum(1 for a in todo if a["state"] not in ("queued", "running"))
        part = (job.current / job.total) if job.active and job.total else 0
        return min(1.0, (finished + part) / max(1, len(todo)))

    @staticmethod
    def eta(job) -> float | None:
        todo = [a for a in job.accounts if not (a["state"] == "skipped" and "earlier" in a["message"])]
        finished = [a for a in todo if a["state"] not in ("queued", "running")]
        if not finished:
            return job.eta_seconds()
        per = sum(a["elapsed"] for a in finished) / len(finished)
        remaining = sum(1 for a in todo if a["state"] == "queued")
        return per * remaining + (job.eta_seconds() or 0)

    def queue_row(self, i: int, acc: dict, job):
        state = acc["state"]
        running = state == "running"
        row = ui.row().classes("w-full items-center gap-3.5 px-5 py-3.5 no-wrap").style(
            f"border-bottom:1px solid {C['line']}")
        if running:
            row.classes("bg-[#302a37]").style(f"box-shadow: inset 2px 0 0 {C['magenta']}")
        with row:
            ui.label(f"{i + 1:02d}").classes("w-5 text-[13px] text-[#aaa7ae]")
            with ui.column().classes("flex-1 gap-1 min-w-0"):
                with ui.row().classes("items-center gap-2 no-wrap"):
                    ui.label(f"@{acc['username']}").classes("text-lg font-medium truncate")
                    platform_tag(acc["platform"])
                text, bad = self.row_text(acc, job, i)
                ui.label(text).classes("text-[13px] truncate").style(f"color:{'#ff7d8c' if bad else '#aaa7ae'}")
                if running and job.total:
                    ui.linear_progress(job.current / job.total, show_value=False, size="12px", color="accent").props(
                        "square track-color=dark")
            if running:
                badge(f"{job.current}/{job.total}" if job.total else "RUNNING", "info")
            else:
                badge(*reversed(STATES.get(state, ("neutral", state.upper()))))
            if not job:
                ui.button(icon="close", on_click=lambda a=acc: self.remove(self.find(a))).props(
                    "flat dense round size=sm").classes("text-[#d5d3d6]")

    def find(self, acc: dict) -> dict:
        return next(a for a in self.queue if a["platform"] == acc["platform"] and a["username"] == acc["username"])

    @staticmethod
    def row_text(acc: dict, job, i: int) -> tuple[str, bool]:
        state = acc["state"]
        if state == "running":
            text = f"Collecting posts {job.current}/{job.total}" if job.total else "Connecting…"
            return text + (f" · {job.extra}" if job.extra else ""), False
        if state == "queued":
            nxt = job and job.status == "waiting" and job.note and \
                next((a for a in job.accounts if a["state"] == "queued"), None) is acc
            return ("Queued · " + job.note) if nxt else "Queued", False
        if state == "done":
            return (f"Done in {duration(acc['elapsed'])} · {acc['posts']:,} posts · {acc['comments']:,} comments"
                    + (f" · {acc['message']}" if acc["message"] else ""), "failed" in acc["message"])
        if state == "db":
            return f"Exported from the database · {acc['posts']:,} posts · {acc['comments']:,} comments", False
        if state == "skipped":
            return f"Skipped: {acc['message'] or 'stopped'}", False
        return f"Skipped: {acc['message'] or 'no posts retrieved'}", True

    # ------------------------------------------------------------------ exported files
    @ui.refreshable_method
    def files_panel(self):
        job = service.JOB if self.showing_job() else None
        files = job.exported if job else []
        if not job or job.options.get("export_fmt", "0") == "0":
            return
        folder = job.options.get("export_folder") or service.EXPORT_DIR
        with ui.column().classes("w-full gap-2 px-5 py-4 rounded bg-[#28232e]"):
            with ui.row().classes("w-full items-center justify-between no-wrap"):
                ui.label(f"EXPORTED FILES · {os.path.abspath(folder)}").classes(
                    "text-[13px] font-bold text-[#aaa7ae] truncate")
                with ui.row().classes("items-center gap-2 no-wrap"):
                    done = len({f["username"] for f in files})
                    ui.label(f"{done} of {len(job.accounts)}").classes("text-[13px] text-[#aaa7ae]")
                    ui.button(icon="folder_open", on_click=lambda: service.open_path(os.path.abspath(folder))).props(
                        "flat dense round size=sm").classes("text-[#d5d3d6]").tooltip("Open folder")
            if not files:
                ui.label("Files appear here as each account finishes.").classes("text-[13px] text-[#aaa7ae]")
            for f in files:
                with ui.row().classes("w-full items-center gap-3 px-3 py-2.5 bg-[#302a37] no-wrap cursor-pointer").on(
                        "click", lambda p=f["path"]: service.open_path(p)):
                    ui.icon("description", size="18px")
                    ui.label(os.path.basename(f["path"])).classes("flex-1 text-[13px] truncate")
                    ui.label(f"{f['size'] / 1_048_576:.1f} MB").classes("text-[13px] text-[#aaa7ae]")
                    ui.icon("open_in_new", size="16px")
