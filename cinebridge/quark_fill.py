"""One user-confirmed missing episode per transfer. Never retry a write."""

import secrets
import threading

from fastapi import HTTPException

from .quark_episode import Gap, check_selection, requested_item
from .quark_titles import episode_of, norm

ACTIVE = ("pending", "indexing", "scanning")


def remember_import(session, ref):
    if ref:
        old = session.get("channel_imports", [])
        session["channel_imports"] = [ref, *(item for item in old if item != ref)][:500]


def directory(client, folder):
    seen = set()
    for page in range(1, 51):
        listing = client.files(folder, "", page)
        for row in listing["items"]:
            if row["fid"] in seen:
                raise ValueError("目录正在变化，请稍后重新检查")
            seen.add(row["fid"])
            yield row
        if not listing["has_more"]:
            return
    raise ValueError("目录过大，无法核对是否重复，请指定季目录")


def prepare(library, client, private, body):
    gap = Gap(**private["gap"])
    requested_item(library.cinema, gap)
    if body.folder == "0":
        raise ValueError("补集需要指定一个季目录，不能直接放进网盘根目录")
    if body.season_ticket:
        confirmed = library.resolve(body.season_ticket, "season")
        if confirmed["gap"] != private["gap"]:
            raise ValueError("季目录与当前剧集不一致，请重新选择")
        trail = next((p for p in confirmed["paths"] if p and p[-1]["folder"] == body.folder), None)
        if not trail:
            raise ValueError("未找到对应的季目录，请重新选择")
        if len(trail) > 1 and not any(
            r["kind"] == "folder" and r["fid"] == body.folder and norm(r["name"]) == norm(trail[-1]["name"])
            for r in directory(client, trail[-2]["folder"])
        ):
            library.invalidate_pages()
            raise ValueError("季目录已更名或移动，请重新核对目录")
        path = " / ".join(r["name"] for r in trail)
    elif body.manual_path:
        path = body.manual_path
    else:
        raise ValueError("请确认补集的保存目录")
    selected = check_selection(private, body.fids, body.reviewed)
    names = {norm(private["choices"][fid]["name"]).casefold() for fid in body.fids}
    if len(names) != len(body.fids):
        raise ValueError("所选文件包含重名项，请重新选择")
    for row in directory(client, body.folder):
        if norm(row["name"]).casefold() in names:
            raise ValueError("目标目录已有同名文件，请先核对网盘或更新片库")
        if row["kind"] == "video":
            sn, ep, _ = episode_of(row["name"], path.split(" / "))
            if (sn, ep) == (gap.season, gap.episode):
                raise ValueError("目标目录可能已有这一集，请先更新片库核对")
    return {
        "id": secrets.token_hex(16),
        "gap": private["gap"],
        "folder": body.folder,
        "path": path,
        "name": selected["name"],
        "size": selected["size"],
    }


def public(job):
    return {k: job[k] for k in ("id", "gap", "state")}


class EpisodeTransfers:
    """Finish a pending task and refresh just its destination, even after closing the UI."""

    def __init__(self, library):
        self.library = library
        self.stop_event = threading.Event()
        self.worker = None
        self.watching = None

    def stop(self):
        self.stop_event.set()
        self.worker = self.watching = None

    def resume(self):
        lib = self.library
        with lib.lock:
            job = lib.read().get("fill")
            if not job or job.get("state") not in ACTIVE:
                return False
            if self.worker and self.watching == job["id"] and self.worker.is_alive():
                return True
            self.stop_event.set()
            self.watching = job["id"]
            self.stop_event = cancel = threading.Event()
            self.worker = threading.Thread(
                target=self._run, args=(job["id"], cancel), daemon=True, name="cue-episode-update"
            )
            self.worker.start()
            return True

    def _run(self, job_id, cancel):
        lib = self.library
        errors = attempts = 0
        while not cancel.wait(0.25 if not attempts else min(1 + attempts * 0.5, 6)):
            attempts += 1
            try:
                with lib.lock:
                    if cancel.is_set():
                        return
                    session = lib.read()
                    job = session.get("fill", {})
                    if job.get("id") != job_id or job.get("state") not in ACTIVE:
                        return
                    task = session.get("task")
                    if job["state"] == "scanning":
                        if lib.cinema.status["state"] == "busy":
                            continue
                        if lib.cinema.status["state"] == "idle":  # restarted while scanning
                            lib.cinema.start()
                            continue
                        job["state"] = "completed" if lib.cinema.has_episode(job) else "unverified"
                        lib.write(session)
                        return
                found = None
                with lib.reader() as (client, _):
                    if job["state"] == "pending":
                        if not task or task.get("fill") != job_id:
                            raise ValueError("请核对转存状态")
                        status = client.task(task["id"], task["retry"])
                    else:
                        found = next(
                            (
                                f
                                for f in directory(client, job["folder"])
                                if f["kind"] == "video"
                                and norm(f["name"]) == norm(job["name"])
                                and (not job["size"] or f["size"] == job["size"])
                            ),
                            None,
                        )
                with lib.lock:
                    if cancel.is_set():
                        return
                    session = lib.read()
                    current = session.get("fill", {})
                    if current != job:
                        return
                    if job["state"] == "pending":
                        if task != session.get("task"):
                            return
                        if status == "pending":
                            session["task"]["retry"] += 1
                            if attempts >= 90:
                                current["state"] = "check"
                        else:
                            session.pop("task")
                            lib.invalidate_pages()
                            if status == "completed":
                                remember_import(session, task.get("channel_ref"))
                                current["state"] = "indexing"
                                attempts = 0
                            else:
                                current["state"] = "failed"
                    elif (
                        lib.cinema.status.get("state") == "busy" and lib.cinema.status.get("phase") == "scan"
                    ):
                        continue
                    elif found and lib.cinema.add_episode(job, found):
                        current["state"] = "completed"
                        lib.invalidate_pages()
                    elif attempts >= 6:
                        # The provider may rename files or expose changes late.
                        lib.cinema.start()
                        current["state"] = "scanning"
                    lib.write(session)
                    if current["state"] not in ACTIVE:
                        return
                errors = 0
            except (OSError, ValueError, HTTPException):
                errors += 1
                if errors >= 4:
                    with lib.lock:
                        if cancel.is_set():
                            return
                        session = lib.read()
                        job = session.get("fill", {})
                        if job.get("id") == job_id:
                            job["state"] = "check" if session.get("task") else "unverified"
                            lib.write(session)
                    return
