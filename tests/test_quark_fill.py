"""Episode repair through the real local API, using a disposable drive and a public-feed fixture."""

import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from test_quark import HEADERS, LOCAL, SHARE, Provider, login
from test_quark_channel import NAME, done, message
from test_quark_cinema import episode, snapshot

from cinebridge import quark
from cinebridge import quark_channel as feed
from cinebridge.app import create_app
from cinebridge.quark_episode import Gap, destination_candidates, episode_rank, gaps, share_match

BASE = "/api/quark/"
GAP = Gap(uid="a" * 32, season=3, episode=7)
TITLE = "海上来信"


@pytest.mark.parametrize(
    "text,rank",
    [
        ("第三季第七集", 5),
        ("S03E07", 5),
        ("3x07", 5),
        ("第一季至第六季", 4),
        ("1–6季合集", 4),
        ("S01-S06", 4),
        ("全六季", 4),
        ("S03E06-S03E08", 4),
        ("第三季 10集全", 4),
        ("第三季 全十集", 4),
        ("第三季 更新至第八集", 4),
        ("第3季 第2集", -1),
        ("S03E08", -1),
        ("第十季", -1),
        ("S03 第八集", -1),
        ("第1-2季", -1),
        ("第15季", -1),
        ("全集", 2),
        ("2023年 1080p 8.6分", 1),
    ],
)
def test_public_season_rank(text, rank):
    assert episode_rank(TITLE + " " + text, GAP)[0] == rank


@pytest.mark.parametrize(
    "name,trail,kind,expected",
    [
        ("S03E07.mkv", [], "video", "exact"),
        ("S03E08.mkv", [], "video", "different"),
        ("S03E07.mkv", ["S02"], "video", "different"),
        ("S03E07.chs.srt", ["全六季"], "subtitle", "exact"),
        ("第三季第七集.mp4", ["1-6季"], "video", "exact"),
        ("第7集.mp4", ["Season 3"], "video", "exact"),
        ("第7集.mp4", ["全六季"], "video", "number"),
        ("第7集.mp4", ["S04"], "video", "different"),
        ("07.mkv", [], "video", "number"),
        ("没有编号.mkv", [], "video", "unknown"),
        ("03.txt", [], "file", "blocked"),
        ("S01", [], "folder", "other-season"),
        ("第三季", [], "folder", "season"),
        ("电影合集", [], "folder", "browse"),
    ],
)
def test_share_rows(name, trail, kind, expected):
    assert share_match({"name": name, "kind": kind}, trail, GAP) == expected


def test_gaps_ignore_specials_duplicates_and_unobserved_tails():
    files = [
        {"season": n, "episode": ep}
        for n, eps in [(0, [1, 4]), (1, [2, 2, 4]), (2, [7, 9]), (3, [0, 1, 2]), (4, [5, 501])]
        for ep in eps
    ]
    assert gaps(files) == {"1": [1, 3], "2": [8]}


def test_never_guess_between_roots_or_editions():
    root = {"name": "剧", "folder": "myshows", "kind": "series"}

    def choices(paths, roots=None):
        item = {"files": [{"season": 3, "episode": i + 1, "folder": p} for i, p in enumerate(paths)]}
        return [p for _, p in destination_candidates(item, 3, roots or [root])]

    assert choices(["剧 / 海上来信 / 第三季 / 4K", "剧 / 海上来信 / 第三季 / 1080P"]) == [
        ("剧", TITLE, "第三季")
    ]
    assert len(choices(["剧 / A / 第三季", "剧 / B / S03"])) == 2
    assert choices(["剧 / A / S03"], [root, dict(root, folder="other")]) == []
    assert choices(["剧 / A / S03"], [dict(root, folder="0")]) == []
    assert choices(["剧"]) == []
    assert choices(["剧 / A / 第3集"]) == []


def folder(fid, name):
    return dict(fid=fid, file_name=name, dir=True, file_type=0, share_fid_token="token-" + fid)


def file(fid, name="海上来信.S01E01.mkv"):
    return dict(fid=fid, file_name=name, file_type=1, size=500_000_000, share_fid_token="token-" + fid)


class EpisodeDrive(Provider):
    def __init__(self):
        super().__init__()
        self.saves = []
        self.tasks = []
        self.contents = []
        self.immediate = False
        self.fail = False
        self.pending = False
        self.tree = {
            "0": [folder("shows", "剧")],
            "shows": [folder("series", TITLE)],
            "series": [folder("myS1", "第一季"), folder("myS2", "第二季")],
            "myS1": self.contents,
            "myS2": [],
        }
        self.share = {
            "0": [folder("bundle", TITLE + " 全两季")],
            "bundle": [folder("other", "S02"), folder("target", "S01")],
            "target": [
                file("wrong", "海上来信.S01E02.mkv"),
                file("right"),
                file("sub", "海上来信.S01E01.chs.srt"),
                file("doc", "readme.txt"),
                file("unsure", "未标注.mkv"),
            ],
            "other": [file("other1", "海上来信.S02E01.mkv")],
        }

    def __call__(self, req):
        path = req.url.path
        params = req.url.params

        def ok(d, total=None):
            return httpx.Response(
                200, json={"code": 0, "status": 200, "data": d, "metadata": {"_total": total}}
            )

        if path.endswith("/file/sort"):
            rows = self.tree[params["pdir_fid"]]
            return ok({"list": rows}, len(rows))
        if path.endswith("/file/search"):
            return ok({"list": []}, 0)
        if path.endswith("/share/sharepage/detail"):
            assert params["stoken"] == "share-secret"
            rows = self.share[params["pdir_fid"]]
            return ok({"list": rows}, len(rows))
        if path.endswith("/share/sharepage/save"):
            body = json.loads(req.content)
            self.saves.append(body)
            if self.immediate:
                self.added()
                return ok({"finish": True})
            return ok({"task_id": "task1"})
        if path.endswith("/task"):
            self.tasks.append(params["task_id"])
            if self.fail:
                return ok({"status": 3})
            if not self.pending:
                self.added()
            return ok({"status": 0 if self.pending else 2})
        return super().__call__(req)

    def added(self):
        body = self.saves[-1]
        for f in self.share[body["pdir_fid"]]:
            if f["fid"] in body["fid_list"]:
                self.tree[body["to_pdir_fid"]].append(dict(f, fid="saved" + f["fid"]))


def seed(wall, extra=()):
    rows = [
        episode(
            "local" + str(i),
            f"S{season:02}E{n:02}.mkv",
            root_name="剧",
            source="shows",
            path=[TITLE, "第一季" if season == 1 else "第二季"],
        )
        for i, (season, n) in enumerate([(1, 2), (1, 3), (2, 1)])
    ]
    scan = snapshot(*rows, *extra)
    scan["sources"] = [{"name": "剧", "folder": "shows", "kind": "series"}]
    wall.publish(scan, {"auto": False, "online": False}, wall.cancel)
    return wall.wall()["items"][0]["id"]


def public_history(name, before=0, **kwargs):
    body = message(10, f"{TITLE} 全两季<br>{SHARE}", name)
    body += message(11, f"{TITLE} 第二季<br>{SHARE}", name)
    body += message(12, f"{TITLE} S01E01<br>{SHARE}", name)
    body += message(13, f"示例电影 · 2026<br>{SHARE}", name)
    return feed.parse_page(body, name, before)


@pytest.fixture
def flow(tmp_path, monkeypatch):
    drive = EpisodeDrive()
    monkeypatch.setattr(quark, "transport", lambda: httpx.MockTransport(drive))
    monkeypatch.setattr(feed, "fetch", public_history)
    app = create_app(tmp_path, worker=False)
    with TestClient(app, base_url=LOCAL, client=("127.0.0.1", 5511), headers=HEADERS) as client:
        login(client, drive)
        lib = app.state.quark
        uid = seed(lib.cinema)
        lib.channel.start("@" + NAME)
        done(lib.channel.slots[0])
        yield client, drive, lib, dict(uid=uid, season=1, episode=1)
        lib.transfers.stop()


def post(c, route, **data):
    response = c.post(BASE + route, json=data)
    assert response.is_success, response.text
    assert not any(k in response.text for k in ("token-right", "share-secret", "Ab12", "private-cookie"))
    return response.json()


def open_share(flow):
    c, drive, lib, gap = flow
    assert lib.cinema.item(gap["uid"])["gaps"] == {"1": [1]}
    dest = post(c, "library/destination", **gap)
    assert dest["automatic"] and [r["folder"] for r in dest["paths"][0]] == ["shows", "series", "myS1"]
    listing = post(c, "channel/search", query=TITLE, gap=gap)
    assert [x["post"] for x in listing["items"]] == [12, 10] and listing["other_episodes"] == 1
    ref = listing["items"][1]["shares"][0]["ref"]
    root = post(c, "share/preview", channel_ref=ref, gap=gap)
    assert root["items"][0]["match"] == "season"
    season = post(c, "share/browse", id=root["id"], folder="bundle")
    listing = post(c, "share/browse", id=season["id"], folder="target")
    assert [r["match"] for r in listing["items"]] == ["different", "exact", "exact", "blocked", "unknown"]
    assert [p["folder"] for p in listing["trail"]] == ["bundle", "target"]
    assert not drive.saves
    return ref, dict(id=listing["id"], folder="myS1", fids=["right", "sub"], season_ticket=dest["ticket"])


def finish(c, lib, result):
    job = result["fill"]["id"]
    lib.transfers.worker.join(5)
    assert not lib.transfers.worker.is_alive()
    return post(c, "share/status", job=job)


@pytest.mark.parametrize("immediate", [True, False])
def test_user_confirmed_episode_single_write_and_automatic_reindex(flow, immediate):
    c, drive, lib, gap = flow
    drive.immediate = immediate
    ref, body = open_share(flow)
    revision = lib.cinema.revision
    reply = post(c, "share/save", **body)
    assert reply["status"] == "pending"
    assert not c.post(BASE + "share/save", json=body).is_success
    assert not c.post(BASE + "share/status", json={"job": "b" * 32}).is_success
    # No status calls are needed to publish the saved video.
    assert finish(c, lib, reply)["status"] == "completed"
    assert len(drive.saves) == 1
    saved = drive.saves[0]
    assert saved["pdir_fid"] == "target" and saved["to_pdir_fid"] == "myS1"
    assert saved["fid_list"] == ["right", "sub"] and saved["fid_token_list"] == ["token-right", "token-sub"]
    assert lib.cinema.revision != revision and lib.cinema.item(gap["uid"])["gaps"] == {}
    assert ref in lib.read()["channel_imports"]
    assert not c.post(BASE + "library/destination", json=gap).is_success
    assert not c.post(BASE + "share/preview", json={"gap": gap, "link": SHARE}).is_success
    assert not c.post(BASE + "share/save", json=body).is_success


def test_nested_browse_cannot_select_whole_season_or_another_episode(flow):
    c, drive, _, gap = flow
    root = post(c, "share/preview", link=SHARE, gap=gap)
    assert not c.post(BASE + "share/browse", json={"id": root["id"], "folder": "target"}).is_success
    child = post(c, "share/browse", id=root["id"], folder="bundle")
    parent = post(c, "share/browse", id=child["id"], folder="0")
    assert not parent["trail"]
    _, body = open_share(flow)
    for bad in (
        dict(id=root["id"], fids=["bundle"]),
        dict(fids=["sub"]),
        dict(fids=["doc"]),
        dict(fids=["wrong"], reviewed=True),
        dict(fids=["right", "unsure"], reviewed=True),
        dict(fids=["unsure"]),
        dict(fids=["right", "right"]),
        dict(folder="myS2"),
        dict(folder="0", manual_path="根目录", season_ticket=""),
        dict(season_ticket=""),
    ):
        assert not c.post(BASE + "share/save", json=body | bad).is_success
    assert not drive.saves


@pytest.mark.parametrize("existing", ["海上来信.S01E01.mkv", "01.mp4", "其他编码.S01E01.mkv"])
def test_duplicate_in_live_folder_aborts_before_transfer(flow, existing):
    c, drive, _, _ = flow
    _, body = open_share(flow)
    drive.contents.append(file("already", existing))
    assert not c.post(BASE + "share/save", json=body).is_success
    assert drive.saves == []


def test_review_generic_name_manual_target_and_later_rescan(flow):
    c, drive, lib, gap = flow
    _, body = open_share(flow)
    body.update(fids=["unsure"], season_ticket="", manual_path="剧 / 海上来信 / 第一季", reviewed=True)
    reply = post(c, "share/save", **body)
    assert finish(c, lib, reply)["status"] == "completed"
    uid = seed(
        lib.cinema,
        [
            episode(
                "savedunsure",
                "未标注.mkv",
                path=[TITLE, "第一季"],
                root_name="剧",
                source="shows",
                size=500_000_000,
            )
        ],
    )
    assert not lib.cinema.item(uid)["gaps"]
    assert [r["fid"] for r in lib.cinema.item(uid)["files"]].count("savedunsure") == 1
    # Deleted files never come back from a saved annotation.
    assert seed(lib.cinema) == gap["uid"] and lib.cinema.item(uid)["gaps"] == {"1": [1]}


def test_failed_provider_task_keeps_gap_and_does_not_mark_imported(flow):
    c, drive, lib, gap = flow
    drive.fail = True
    ref, body = open_share(flow)
    reply = post(c, "share/save", **body)
    assert finish(c, lib, reply)["status"] == "failed"
    assert lib.cinema.item(gap["uid"])["gaps"] and ref not in lib.read().get("channel_imports", [])
    assert len(drive.saves) == 1 and not drive.contents


def test_restart_resumes_polling_but_never_resubmits_the_save(flow):
    c, drive, lib, gap = flow
    _, body = open_share(flow)
    drive.pending = True
    reply = post(c, "share/save", **body)
    deadline = time.monotonic() + 2
    while not drive.tasks and time.monotonic() < deadline:
        time.sleep(0.01)
    worker = lib.transfers.worker
    lib.transfers.stop()
    worker.join(2)
    assert drive.tasks and lib.read()["fill"]["state"] == "pending"
    drive.pending = False
    assert c.get(BASE + "library").is_success
    assert finish(c, lib, reply)["status"] == "completed"
    assert not lib.cinema.item(gap["uid"])["gaps"] and len(drive.saves) == 1


def test_renamed_season_invalidates_cached_path_before_any_write(flow):
    c, drive, _, gap = flow
    _, body = open_share(flow)
    drive.tree["series"][0]["file_name"] = "已另作他用"
    reply = c.post(BASE + "share/save", json=body)
    assert reply.status_code == 409 and not drive.saves
    dest = post(c, "library/destination", **gap)
    assert not dest["paths"] and not dest["automatic"]


@pytest.mark.parametrize("name", ["第4季全十集", "第四季全集", "S04-S06季全", "第4季 第6集", "第4季 第5–7集"])
def test_not_the_first_season(name):
    gap = Gap(uid="1" * 32, season=1, episode=1)
    assert episode_rank(name, gap)[0] == -1


def test_season_with_chinese_episode_range_is_not_a_different_season():
    assert episode_rank("第三季1-10集", GAP)[0] == 4
    assert share_match({"kind": "video", "name": "S03E07.mp4"}, ["S03E09"], GAP) == "different"
