"""Explicit, reversible Quark moves. Only available on the local command line.

The indexing and web interfaces don't invoke these writes. An authenticated journal
lives outside the repo. Every move, including an uncertain result, can be checked
against the live listings by file ID without guessing from a similar name.
"""

import argparse
import json
import os
import re
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

from cryptography.fernet import InvalidToken

from .core import Store
from .quark import FID, Quark, SessionExpired
from .quark_routes import QuarkLibrary

FORMAT = "cue-quark-moves-1"
DIFFERENT = "文件位置、名称或大小已经变化，请核对后再操作"
COLLISION = "目标目录有同名内容，已跳过，未覆盖"
UNCERTAIN = "尚未确认移动结果，请重新检查两侧目录"


def identity(row):
    # A folder's aggregate size changes as the service recalculates it.
    return {k: row[k] for k in ("fid", "name", "kind", "size") if k != "size" or row["kind"] != "folder"}


def folded(name):
    return unicodedata.normalize("NFKC", name).strip().casefold()


def contents(client, folder):
    """Bounded, paginated reads. Never use an incomplete listing for a move."""
    if not re.fullmatch(FID, folder):
        raise ValueError(DIFFERENT)
    seen = {}
    for page in range(1, 1001):
        data = client.files(folder, "", page)
        for f in data["items"]:
            if f["fid"] in seen:
                raise ValueError(DIFFERENT)
            seen[f["fid"]] = identity(f)
        if not data["has_more"]:
            if data.get("total") is not None and data["total"] != len(seen):
                raise ValueError(DIFFERENT)
            return seen
        if not data["items"]:
            break
        time.sleep(0.12)
    raise ValueError("未能读完整个目录，已暂停")


def check_roots(client, log):
    if log.get("format") != FORMAT or not log.get("roots"):
        raise ValueError("不支持的整理记录")
    top = contents(client, "0")
    if not all(top.get(r["fid"]) == r and r["kind"] == "folder" for r in log["roots"]):
        raise ValueError("当前账号或原始一级目录与记录不一致，已暂停")


def checkpoint(store, path, log):
    raw = store.cipher.encrypt(json.dumps(log, ensure_ascii=False, separators=(",", ":")).encode())
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        temp.write(raw)
        temp.flush()
        os.fsync(temp.fileno())
    os.replace(temp.name, path)


def read_journal(store, path):
    try:
        record = json.loads(store.cipher.decrypt(path.read_bytes()))
        if record["format"] == FORMAT and isinstance(record["moves"], list):
            return record
    except (InvalidToken, KeyError, TypeError, ValueError, OSError):
        pass
    raise ValueError("无法读取整理记录，请使用本机原有的 Cue 密钥和完整记录")


def position(row, origin, target):
    fid = row["fid"]
    if origin.get(fid) == row and fid not in target:
        if any(folded(i["name"]) == folded(row["name"]) for i in target.values()):
            return "conflict"
        return "ready"
    if target.get(fid) == row and fid not in origin:
        return "complete"
    return "changed"


def transfer(client, source, target, rows, *, before, after):
    """Preflight all members, commit intention, issue once and verify both sides.

    At most one write for each invocation. Any timeout requires a separate, fresh
    reconciliation. The caller must persist the intention before making a request.
    """
    if (
        not rows
        or len(rows) > 30
        or source == target
        or len({r["fid"] for r in rows}) != len(rows)
        or any(r["fid"] in {source, target} for r in rows)
    ):
        raise ValueError(DIFFERENT)
    origin = contents(client, source)
    incoming = contents(client, target)
    states = [position(row, origin, incoming) for row in rows]
    if len(set(folded(r["name"]) for r in rows)) != len(rows) or "conflict" in states:
        raise ValueError(COLLISION)
    if set(states) != {"ready"}:
        raise ValueError(DIFFERENT)
    before()
    try:
        client._drive(
            "/file/move",
            body={
                "action_type": 1,
                "exclude_fids": [],
                "filelist": [r["fid"] for r in rows],
                "to_pdir_fid": target,
            },
            error="夸克未接受移动请求",
        )
    except (ValueError, OSError):
        # A lost response doesn't establish that nothing happened.
        pass
    for wait in (0.4, 0.9, 1.7, 3.5, 6):
        time.sleep(wait)
        dest = contents(client, target)
        old = contents(client, source)
        if all(position(r, old, dest) == "complete" for r in rows):
            if any(k not in dest or dest[k] != v for k, v in incoming.items()):
                raise ValueError(DIFFERENT)
            after()
            return
    raise ValueError(UNCERTAIN)


def inspect_moves(client, log):
    check_roots(client, log)
    cache = {}
    for move in reversed(log["moves"]):
        for folder in (move["source"], move["target"]):
            if folder not in cache:
                cache[folder] = contents(client, folder)
                time.sleep(0.10)
        # Inspect from the perspective of restoring the old location.
        yield move, position(move["file"], cache[move["target"]], cache[move["source"]])


def restore(client, store, path, *, apply=False):
    log = read_journal(store, path)
    checks = list(inspect_moves(client, log))
    ready = [m for m, state in checks if state == "ready"]
    done = sum(s == "complete" for _, s in checks)
    print(
        f"共 {len(checks)} 项，可还原 {len(ready)} 项，原位置已有 {done} 项，位置变化或冲突 {len(checks) - len(ready) - done} 项。"
    )
    print("保留全部内容和新建的空目录。还原文件夹时，文件夹内现有的内容也会一起移动。")
    if not apply or not ready:
        return
    if input("输入「确认还原」并回车执行，直接回车退出。").strip() != "确认还原":
        print("已取消，未改变网盘。")
        return

    def save_status(move, state):
        move["state"] = state
        checkpoint(store, path, log)

    for n, m in enumerate(ready, 1):
        transfer(
            client,
            m["target"],
            m["source"],
            [m["file"]],
            before=lambda m=m: save_status(m, "undoing"),
            after=lambda m=m: save_status(m, "restored"),
        )
        print(f"已还原 {n} / {len(ready)}", flush=True)
    print("移动已逐项核对。请在 Cue 片库中刷新目录。")


def main():
    parser = argparse.ArgumentParser(description="在本机检查并还原夸克网盘移动记录。默认只读。")
    parser.add_argument("journal", type=Path)
    parser.add_argument("--after", type=Path, help="先确认较新一轮的移动均已还原")
    parser.add_argument("--restore", action="store_true", help="先检查，再要求输入确认")
    args = parser.parse_args()
    directory = Path(os.environ.get("CINEBRIDGE_DATA", Path.home() / ".local/share/cinebridge"))
    if not (directory / "cinebridge.db").is_file():
        sys.exit("找不到原有 Cue 数据，请在原电脑上使用。")
    store = Store(directory)
    try:
        session = QuarkLibrary(store).read()
        if not session:
            sys.exit("请先在 Cue 登录同一个夸克账号。")
        client = Quark(session["cookies"])
        if args.after:
            later = read_journal(store, args.after)
            if any(state != "complete" for _, state in inspect_moves(client, later)):
                sys.exit("请先检查或还原较新一轮的移动，以免把嵌套文件夹移到错误位置。")
        restore(client, store, args.journal, apply=args.restore)
    except (SessionExpired, ValueError, OSError, EOFError, KeyboardInterrupt):
        sys.exit("操作已停止。请核对登录和目录后重新检查，已确认的移动仍有记录。")


if __name__ == "__main__":
    main()
