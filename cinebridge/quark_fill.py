"""Confirmed episode imports, one video per transfer. Never replay a cloud write."""

import secrets
import threading
import time

from fastapi import HTTPException

from .quark import ProviderRejected
from .quark_episode import Gap, check_selection, covered, destination_candidates, requested_item
from .quark_scan import EXTRA, PRIVATE
from .quark_titles import EP, TECH, episode_of, norm

ACTIVE = ("queued", "submitting", "pending", "indexing", "scanning")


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


def check_trail(client, trail):
    for parent, child in zip(trail, trail[1:], strict=False):
        if not any(
            r["kind"] == "folder" and r["fid"] == child["folder"] and norm(r["name"]) == norm(child["name"])
            for r in directory(client, parent["folder"])
        ):
            raise ValueError("季目录已更名或移动，请重新核对目录")


def inventory(client, folder, parts, item, season):
    """Check the destination plus edition folders directly under the season.

    A user may have added the missing file in a sibling quality folder since
    the last scan. Never expand an unrelated tree just to check that possibility.
    """
    names, blocked = set(), set()
    known = set()
    prefix = tuple(norm(p) for p in parts)
    for f in item["files"]:
        if f["season"] == season and f.get("folder"):
            path = tuple(norm(p) for p in f["folder"].split(" / "))
            if len(path) > len(prefix) and path[: len(prefix)] == prefix:
                known.add(path[len(prefix)])

    def record(row, path):
        sn, ep, _ = episode_of(row["name"], path)
        if sn == season and ep:
            blocked.update(covered(row["name"], sn, ep))

    editions = {}
    for row in directory(client, folder):
        name = norm(row["name"])
        names.add(name.casefold())
        if row["kind"] == "video":
            record(row, parts)
        elif (
            row["kind"] == "folder"
            and (name in known or TECH.search(name))
            and not (EXTRA.fullmatch(name) or PRIVATE.search(name) or EP.fullmatch(name) or name.isdecimal())
        ):
            editions[row["fid"]] = name
    if len(editions) > 12:
        raise ValueError("季目录下版本过多，请指定具体版本目录")
    for fid, name in editions.items():
        for row in directory(client, fid):
            if row["kind"] == "video":
                record(row, [*parts, name])
    return names, blocked


def check_duplicates(client, folder, path, names, gap, item):
    existing, blocked = inventory(client, folder, path.split(" / "), item, gap.season)
    if existing & names:
        raise ValueError("目标目录已有同名文件，请先核对网盘或更新片库")
    if gap.episode in blocked:
        raise ValueError("目标目录可能已有这一集，请先更新片库核对")


def prepare(library, client, private, body):
    gap = Gap(**private["gap"])
    item = requested_item(library.cinema, gap)
    if body.folder == "0":
        raise ValueError("补集需要指定一个季目录，不能直接放进网盘根目录")
    if body.season_ticket:
        confirmed = library.resolve(body.season_ticket, "season")
        if confirmed["gap"] != private["gap"]:
            raise ValueError("季目录与当前剧集不一致，请重新选择")
        trail = next((p for p in confirmed["paths"] if p and p[-1]["folder"] == body.folder), None)
        if not trail:
            raise ValueError("未找到对应的季目录，请重新选择")
        try:
            check_trail(client, trail[-2:])
        except ValueError:
            library.invalidate_pages()
            raise
        path = " / ".join(r["name"] for r in trail)
    elif body.manual_path:
        path = body.manual_path
    else:
        raise ValueError("请确认补集的保存目录")
    selected = check_selection(private, body.fids, body.reviewed)
    names = {norm(private["choices"][fid]["name"]).casefold() for fid in body.fids}
    if len(names) != len(body.fids):
        raise ValueError("所选文件包含重名项，请重新选择")
    check_duplicates(client, body.folder, path, names, gap, item)
    return {
        "id": secrets.token_hex(16),
        "gap": private["gap"],
        "folder": body.folder,
        "path": path,
        "name": selected["name"],
        "size": selected["size"],
    }


def public(job):
    result = {k: job[k] for k in ("id", "gap", "state")}
    if batch := job.get("batch"):
        result["batch"] = {k: batch[k] for k in ("total", "results", "title")}
    return result


def finish_step(job):
    """Commit one result and remove credentials at the end of the queue."""
    batch = job.get("batch")
    if not batch or job["state"] in (*ACTIVE, "check"):
        return
    state = job["state"]
    result = {"gap": job["gap"], "state": state}
    if job.get("path"):
        result["path"] = job["path"]
    batch["results"].append(result)
    waiting = batch["queue"]
    if state not in ("uncertain", "expired") and waiting:
        job.update(state="queued", gap=waiting[0]["gap"])
        return
    if state in ("uncertain", "expired"):
        batch["results"].extend({"gap": row["gap"], "state": "stopped"} for row in waiting)
    else:
        ok = sum(r["state"] == "completed" for r in batch["results"])
        job["state"] = "completed" if ok == batch["total"] else "partial" if ok else "failed"
    for key in ("queue", "share", "expires", "subject"):
        batch.pop(key, None)


def validate_target(lib, job, row):
    gap = Gap(**row["gap"])
    batch = job["batch"]
    detail = requested_item(lib.cinema, gap)
    if detail["subject"] != batch["subject"] or detail["title"] != batch["title"]:
        raise ValueError("片库匹配已变化")
    sources = lib.cinema.wall(lib.cinema.revision)["sources"]
    choices = destination_candidates(detail, gap.season, sources)
    trail = row["trail"]
    path = tuple(norm(v["name"]) for v in trail)
    if (
        len(choices) != 1
        or choices[0][0]["folder"] != trail[0]["folder"]
        or choices[0][1] != path
        or row["folder"] == "0"
    ):
        raise ValueError("季目录已变化")
    return gap, detail


def submit_next(lib, job, cancel):
    """Re-read both the library and live target before each individual write."""
    row = job["batch"]["queue"][0]
    try:
        gap, item = validate_target(lib, job, row)
        with lib.reader() as (client, _):
            check_trail(client, row["trail"])
            names = {norm(s).casefold() for s in row["names"]}
            check_duplicates(client, row["folder"], row["path"], names, gap, item)
        allowed = True
    except (ValueError, HTTPException):
        allowed = False
    with lib.connected() as (client, session):
        current = session.get("fill")
        if cancel.is_set() or current != job or session.get("task"):
            return
        batch = current["batch"]
        batch["queue"].pop(0)
        current.update({k: row[k] for k in ("gap", "name", "folder", "path", "size")})
        try:
            validate_target(lib, current, row)
        except (ValueError, HTTPException):
            allowed = False
        if time.time() >= batch["expires"]:
            current["state"] = "expired"
        elif not allowed:
            current["state"] = "skipped"
            lib.invalidate_pages()
        else:
            private = {**batch["share"], "parent": row["parent"], "tokens": row["tokens"]}
            current["state"] = "submitting"
            # Persist the one-way boundary before performing the write. A restart
            # while submitting is uncertain and never replays the same request.
            lib.write(session)
            lib.invalidate_pages()
            try:
                task = client.save(private, list(row["tokens"]), row["folder"])
            except ProviderRejected:
                current["state"] = "failed"
            except (ValueError, OSError):
                current["state"] = "uncertain"
            else:
                if task:
                    session["task"] = {
                        "id": task,
                        "retry": 0,
                        "fill": current["id"],
                        "channel_ref": private.get("channel_ref", ""),
                    }
                    current["state"] = "pending"
                else:
                    remember_import(session, private.get("channel_ref"))
                    current["state"] = "indexing"
        finish_step(current)
        lib.write(session)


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
                    if job["state"] == "submitting":
                        job["state"] = "uncertain"
                        finish_step(job)
                        lib.write(session)
                        return
                    if job["state"] == "scanning":
                        if lib.cinema.status["state"] == "busy":
                            continue
                        if lib.cinema.status["state"] == "idle":  # restarted while scanning
                            lib.cinema.start()
                            continue
                        job["state"] = "completed" if lib.cinema.has_episode(job) else "unverified"
                        finish_step(job)
                        lib.write(session)
                        if job["state"] not in ACTIVE:
                            return
                if job["state"] == "queued":
                    submit_next(lib, job, cancel)
                    attempts = errors = 0
                    continue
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
                    finish_step(current)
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
                            finish_step(job)
                            lib.write(session)
                            if job["state"] == "queued":
                                errors = attempts = 0
                                continue
                    return
