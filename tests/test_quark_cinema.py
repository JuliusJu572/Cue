"""All fixtures are synthetic. No network, real drive IDs or credentials are required."""

import threading

import httpx
import pytest
from test_quark import COOKIE, login
from test_quark import pair as pair

from cinebridge import quark_cinema as cinema
from cinebridge import quark_metadata as meta
from cinebridge import quark_scan as scanner
from cinebridge import quark_sources as catalog
from cinebridge.quark_routes import QuarkLibrary
from cinebridge.quark_titles import clean, episode_of, quality, recognize, safe_query, year_of

BASE = "/api/quark/library"
FAKE_IMAGE = b"\xff\xd8\xff" + b"synthetic poster bytes"
SID = "tt1234567"


def movie(fid="clip1", name="测试片.2022.1080p.WEB-DL.mkv", **fields):
    return {
        "fid": fid,
        "name": name,
        "path": [],
        "family": "movie",
        "source": "films",
        "size": 800_000_000,
        "updated": 100,
        "width": 1920,
        "height": 1080,
        "duration": 6000,
        "kind": "video",
        **fields,
    }


def episode(fid, name, **fields):
    return movie(fid, name, family="series", duration=1200, **fields)


def folder(fid, name):
    return {"fid": fid, "kind": "folder", "name": name}


def snapshot(*files, errors=0, limited=False):
    return {
        "files": list(files),
        "sources": [dict(folder="films", name="电影", kind="movie")],
        "stats": dict(folders=1, videos=len(files), requests=2, errors=errors, limited=limited),
    }


def candidate(sid=SID, title="Movie", year=2022, kind="movie"):
    return {
        "title": title,
        "original": title,
        "subject": sid,
        "kind": kind,
        "year": year,
        "cover": f"{catalog.ART}/medium/{sid}/img",
        "episodes": 0,
    }


def publish(wall, *files, online=True):
    token = wall.cancel = threading.Event()
    wall.publish(snapshot(*(files or [movie()])), {"auto": True, "online": online}, token)
    return token


@pytest.mark.parametrize(
    "title,year,label",
    [
        ("测试片.2022.WEB-DL.1080p.x264", 2022, "测试片"),
        ("【电影】银河系漫游指南 (2005) 蓝光", 2005, "银河系漫游指南"),
        ("The.Matrix.1999.2160p", 1999, "The Matrix"),
        ("1917.2019.1080p", 2019, "1917"),
        ("2001.A.Space.Odyssey.1968.1080p", 1968, "2001 A Space Odyssey"),
        ("Blade.Runner.2049.2017.1080p", 2017, "Blade Runner 2049"),
        ("Dune.Part.Two.2024.2160p", 2024, "Dune Part Two"),
        ("无年份.4K.HDR", 0, "无年份"),
        ("新电影.中英双字.2017.HD1080P", 2017, "新电影"),
    ],
)
def test_release_title_and_year(title, year, label):
    assert clean(title) == label
    assert year_of(title) == year


@pytest.mark.parametrize(
    "name,path,expected",
    [
        ("Sky.S02E10.1080p.mkv", [], (2, 10)),
        ("S00E03.mkv", [], (0, 3)),
        ("02x11.avi", [], (2, 11)),
        ("EP03.mp4", ["Season 2"], (2, 3)),
        ("第十二集.mp4", ["我的故事", "第三季"], (3, 12)),
        ("02.mp4", ["我的故事", "S04"], (4, 2)),
        ("S1E2.mp4", ["Season 3"], (1, 2)),
        ("星空.2024.1920x1080.mkv", [], (1, 0)),
    ],
)
def test_numbering(name, path, expected):
    assert episode_of(name, path)[:2] == expected


def test_scan_discovery_paging_visited_set_hidden_extras_and_retries(monkeypatch):
    calls = []
    pages = {
        ("0", 1): [folder("f1", "电影"), folder("p", "我的相册"), folder("w", "工作资料")],
        ("0", 2): [folder("t1", "TV Shows"), folder("a1", "动画")],
        ("f1", 1): [folder("d", "子目录"), folder("foo", "花絮"), folder("hidden", ".temp")],
        ("d", 1): [movie(), folder("f1", "环路"), dict(fid="txt", kind="document", name="notes.txt")],
        ("a1", 1): [],
        ("t1", 1): [dict(movie("e1", "S1E3.mkv"), kind="file")],
    }

    def fetch(fid, page):
        calls.append((fid, page))
        if fid == "t1" and calls.count((fid, page)) == 1:
            raise ValueError
        return dict(items=pages[(fid, page)], has_more=(fid, page) == ("0", 1))

    out = scanner.scan(fetch)
    assert [s["kind"] for s in out["sources"]] == ["movie", "series", "auto"]
    assert out["stats"]["errors"] == 0 and out["stats"]["skipped"] == 2
    assert out["stats"]["folders"] == 4 and out["stats"]["videos"] == 2
    assert calls.count(("t1", 1)) == 2
    assert sorted(r["path"] for r in out["files"]) == [[], ["子目录"]]
    monkeypatch.setattr(scanner, "MAX_REQUESTS", 2)
    assert scanner.scan(fetch)["stats"]["limited"]


def test_scan_partial_error_and_frozen_page():
    roots = [dict(folder="films", name="合集", kind="auto")]

    def failed(*_):
        raise ValueError

    assert scanner.scan(failed, roots)["stats"]["errors"] == 1
    result = scanner.scan(lambda *_: dict(items=[movie()], has_more=True), roots)
    assert result["stats"]["errors"] == 1 and len(result["files"]) == 1


def test_file_grouping_variants_and_non_movies():
    raw = [
        movie("old", "Dune.1984.4K.mkv"),
        movie("new", "Dune.2021.1080p.mkv"),
        movie("second", "Dune.2021.2160p.mkv", width=3840, height=2160),
        movie("second"),
        movie("short", duration=25),
        movie("promo", "Trailer.1080p.mp4"),
        movie("junk", path=["游戏"]),
        movie("private", "IMG_20230102.MOV"),
        movie("class", "入门视频教程.mp4"),
        movie("hidden", ".deleted.mp4"),
        movie("clip", path=["花絮"]),
        movie("sample", "Sample.mkv"),
    ]
    shows = recognize(raw)
    assert [e["year"] for e in shows] == [1984, 2021]
    assert [f["fid"] for f in shows[1]["files"]] == ["second", "new"]
    assert quality(raw[2]) == "4K"
    assert quality(movie(width=0, height=0)) == "1080p"
    assert {e["id"] for e in recognize(raw[:3][::-1])} == {e["id"] for e in shows}


def test_show_and_season_grouping_including_loose_episodes():
    shows = recognize(
        [
            episode("b", "S01E10.mp4", path=["星空", "第一季"]),
            episode("a", "S01E02.mp4", path=["星空", "第一季"]),
            episode("c", "第十集.mkv", path=["星空", "第二季"]),
            episode("d", "Beyond.S01E01.Arrival.1080p.mkv"),
            episode("e", "Beyond.S01E02.Home.1080p.mkv"),
        ]
    )
    assert len(shows) == 2
    assert [(e["title"], e["kind"]) for e in shows] == [("星空", "series"), ("Beyond", "series")]
    assert [(f["season"], f["episode"]) for f in shows[0]["files"]] == [(1, 2), (1, 10), (2, 10)]


@pytest.mark.parametrize(
    "title",
    [
        "",
        "https://example.org",
        "12345678901",
        "网盘提取码",
        "user@example.org",
        "IMG_20241212",
        "/private/media/film",
        "电影",
        "课程记录",
        "字幕分享",
        "name.mkv",
    ],
)
def test_sensitive_or_unhelpful_titles_stay_local(monkeypatch, title):
    monkeypatch.setattr(catalog, "_get", lambda *_: pytest.fail("unexpected outbound request"))
    assert not safe_query(title)
    assert catalog.catalog(title, "movie") == [] and catalog.verify(title, "series") == []
    with pytest.raises(ValueError):
        meta.search_options(title, "movie")


def test_auto_matching_rejects_wrong_year_type_ambiguous_title_and_sequel():
    entry = recognize([movie()])[0]
    row = candidate()
    assert catalog.pick(entry, [row])["title"] == "测试片"
    assert catalog.pick(entry, [dict(row, year=2001)]) is None
    assert catalog.pick(entry, [dict(row, kind="series")]) is None
    assert catalog.pick(entry, [row, dict(row, subject="tt9999999")]) is None
    assert catalog.pick(dict(entry, year=0), [row]) is None
    assert catalog.pick(dict(entry, year=0), [row], [row])["subject"] == SID
    assert catalog.pick(dict(entry, year=0, title="测试片4"), [row], [row]) is None
    assert catalog.pick(dict(entry, aliases=["The Movie"]), [row])["subject"] == SID
    local = dict(row, subject="702", title="测试片")
    assert meta.choose(entry, [local]) == local
    assert meta.choose(entry, [dict(local, episodes=10)]) is None
    assert meta.choose(entry, [dict(local, year=1990)]) is None
    assert meta.choose(entry, [local, dict(local, subject="701")]) is None


def test_fixed_metadata_host_redirects_only(monkeypatch):
    seen = []
    target = f"https://live.metahub.space/poster/medium/{SID}/img"

    def handler(req):
        seen.append(req)
        assert not any(name in req.headers for name in ("cookie", "authorization"))
        if req.url.host == "images.metahub.space":
            return httpx.Response(307, headers={"location": target})
        return httpx.Response(200, content=FAKE_IMAGE, headers={"content-type": "image/jpeg"})

    monkeypatch.setattr(catalog.httpx, "HTTPTransport", lambda **kw: httpx.MockTransport(handler))
    monkeypatch.setattr(catalog, "AGAIN", {})
    assert catalog.artwork(SID) == FAKE_IMAGE and len(seen) == 2
    with pytest.raises(ValueError):
        catalog.artwork("../bad")
    target = "https://example.org/other"
    with pytest.raises(ValueError):
        catalog.artwork(SID)
    with pytest.raises(ValueError):
        catalog._get("http://localhost/")
    assert len(seen) == 3


def test_public_information_is_normalized(monkeypatch):
    raw = {
        "meta": {
            "id": SID,
            "type": "movie",
            "genres": ["Drama", "Sci-Fi"],
            "director": ["导演"],
            "cast": ["甲", "乙"],
            "description": "a" * 600,
            "imdbRating": "7.4",
        }
    }
    monkeypatch.setattr(catalog, "_get", lambda *_: raw)
    result = catalog.facts(SID, "movie")
    assert result["info"] == "剧情 · 科幻" and result["cast"] == "甲、乙"
    assert result["rating"] == "7.4" and len(result["overview"]) == 400
    assert catalog.facts(SID, "series") == {}
    assert catalog.facts("tt0000001", "movie") == {}
    assert catalog.parse_results([{}, None, dict(name="other", id="bad", type="movie")], "movie") == []


def test_no_public_private_crossovers_and_encrypted_cache(pair, monkeypatch, tmp_path):
    c, p = pair
    assert c.get(BASE).status_code == 401
    login(c, p)
    wall = c.app.state.quark.cinema
    token = publish(wall, movie("LocalPrivate123"))
    monkeypatch.setattr(meta, "find_title", lambda e, cache: candidate())
    monkeypatch.setattr(catalog, "artwork", lambda sid: FAKE_IMAGE)
    monkeypatch.setattr(catalog, "facts", lambda *args: dict(info="剧情", rating="9.2"))
    wall.enrich(token)
    result = c.get(BASE)
    card = result.json()["items"][0]
    path = BASE + "/item/" + card["id"]
    poster = "/api/quark/poster/" + card["art"]
    assert result.headers["Cache-Control"] == "no-store" and card["matched"]
    assert "LocalPrivate123" not in result.text and ".mkv" not in result.text and "cover" not in result.text
    assert "items" not in c.get(BASE, params={"revision": result.json()["revision"]}).json()
    assert c.get(path).json()["files"][0]["fid"] == "LocalPrivate123"
    assert c.post(path + "/info", json={}).json()["rating"] == "9.2"
    assert c.get(poster).content == FAKE_IMAGE
    assert c.get(poster).headers["cross-origin-resource-policy"] == "same-origin"
    for target in [BASE, path, poster]:
        assert c.get(target, headers={"sec-fetch-site": "cross-site"}).status_code == 403
        assert c.get(target, headers={"X-Forwarded-For": "192.168.1.1"}).status_code == 403
    assert c.get(BASE, headers={"X-Cue-Request": "0"}).status_code == 403
    assert c.get("/api/quark/poster/" + ("a" * 32)).status_code == 404
    for target in ("/api/cue/state", "/api/connections", "/api/diagnostics"):
        raw = c.get(target).text
        assert "LocalPrivate123" not in raw and card["art"] not in raw
    for path_in_db in tmp_path.glob("cinebridge.db*"):
        raw = path_in_db.read_bytes()
        assert all(s not in raw for s in (b"LocalPrivate123", FAKE_IMAGE, COOKIE.encode(), b"WEB-DL"))
    reopened = QuarkLibrary(c.app.state.store).cinema
    monkeypatch.setattr(catalog, "artwork", lambda *_: pytest.fail("should be cached"))
    assert reopened.poster(card["art"])[0] == FAKE_IMAGE
    assert reopened.wall()["items"][0]["rating"] == "9.2"


def test_group_on_provider_subject_with_independent_progress(pair, monkeypatch):
    c, p = pair
    login(c, p)
    wall = c.app.state.quark.cinema
    rows = [movie("one", "星河.2022.mkv"), movie("two", "Stars.2022.2160p.mkv", width=3840, height=2160)]
    monkeypatch.setattr(meta, "find_title", lambda *_: candidate())
    monkeypatch.setattr(catalog, "facts", lambda *args: dict(info="剧情", rating="8.1"))
    wall.enrich(publish(wall, *rows))
    [card] = c.get(BASE).json()["items"]
    assert card["versions"] == 2 and card["quality"] == "4K"
    path = BASE + "/item/" + card["id"]
    progress = {"fid": "two", "seconds": 59.2, "duration": 100}
    assert c.post(path + "/progress", json=dict(progress, fid="another")).status_code == 400
    assert c.post(path + "/progress", json=dict(progress, seconds=-1)).status_code == 422
    assert c.post(path + "/progress", json=progress).json()["at"] == 59.2
    reopened = QuarkLibrary(c.app.state.store).cinema.item(card["id"])
    assert reopened["files"][0]["progress"]["at"] == 59.2 and reopened["files"][1]["progress"] is None
    assert c.post(path + "/progress", json=dict(progress, done=True)).json()["at"] == 0
    assert c.get(BASE).json()["items"][0]["last"] > 0
    assert c.delete("/api/quark").is_success
    assert not wall.items and not wall.history
    assert c.get(BASE).status_code == 401
    assert not wall.store.get_setting(cinema.WATCH_KEY)
    assert not wall.store.get_setting(cinema.CATALOG_KEY)
    with wall.store.db() as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='quark_art'").fetchone()


def test_manual_choice_is_bound_to_item_and_preserved_across_scans(pair, monkeypatch):
    c, p = pair
    login(c, p)
    wall = c.app.state.quark.cinema
    rows = [movie(), movie("another", "另一部.2023.mp4")]
    publish(wall, *rows)
    first, second = [BASE + "/item/" + record["id"] for record in wall.wall()["items"]]
    monkeypatch.setattr(meta, "search_options", lambda *_: [candidate()])
    result = c.post(first + "/search", json={"title": "Some film"}).json()["items"][0]
    assert "cover" not in result
    body = {"token": result["token"]}
    assert c.post(second + "/match", json=body).status_code == 400
    assert c.post(first + "/match", json=body).json()["matched"] is True
    assert c.post(first + "/match", json=body).status_code == 400
    publish(wall, *rows, online=False)
    assert c.get(first).json()["manual"] is True
    assert c.post(second + "/search", json={"title": "Film"}).status_code == 400
    assert c.post(first + "/info", json={}).json() == {}
    assert c.post(first + "/match", json={"token": ""}).json()["matched"] is False
    assert c.post(first + "/match", json={"token": "http://localhost"}).status_code == 422


def test_incomplete_update_preserves_original_index_and_stop_is_final(pair):
    c, p = pair
    login(c, p)
    wall = c.app.state.quark.cinema
    token = publish(wall)
    before = wall.wall()["items"]
    with pytest.raises(cinema.Cancelled):
        wall.publish(snapshot(movie("no", "Unrelated.mp4"), errors=1), {"auto": True, "online": False}, token)
    assert wall.wall()["items"] == before
    wall.stop()
    with pytest.raises(cinema.Cancelled):
        wall.publish(snapshot(), {"auto": True, "online": True}, token)
    assert wall.wall()["items"] == before


def test_background_scan_with_custom_folder_local_only_and_cooldown(pair, monkeypatch):
    c, p = pair
    login(c, p)
    wall = c.app.state.quark.cinema
    monkeypatch.setattr(meta, "find_title", lambda *_: pytest.fail("metadata disabled"))
    config = {"auto": False, "online": False, "sources": []}
    assert c.post(BASE + "/scan", json={"config": config}).status_code == 400
    root = {"folder": "0", "kind": "movie", "name": "全部文件"}
    assert c.post(BASE + "/scan", json={"config": dict(config, sources=[root])}).status_code == 400
    config["sources"] = [dict(root, folder="films", name="电影")]
    monkeypatch.setattr("cinebridge.quark.Quark.files", lambda *args: dict(items=[movie()], has_more=False))
    started = c.post(BASE + "/scan", json={"config": config})
    assert started.json()["state"] == "busy"
    worker = wall.worker
    assert c.post(BASE + "/scan", json={}).json()["state"] == "busy" and wall.worker is worker
    worker.join(3)
    loaded = c.get(BASE).json()
    assert loaded["status"]["state"] == "done" and not loaded["refresh"]
    assert len(loaded["items"]) == 1 and not loaded["items"][0]["matched"] and not loaded["online"]
    assert c.post(BASE + "/scan", json={"automatic": True}).json()["state"] == "done"
    assert worker is wall.worker
    assert c.post(BASE + "/stop", json={}).is_success


def test_disconnection_during_match_never_revives_index(pair, monkeypatch):
    c, p = pair
    login(c, p)
    wall = c.app.state.quark.cinema
    token = publish(wall)

    def disconnect(*args):
        c.app.state.quark.reset()
        return candidate()

    monkeypatch.setattr(meta, "find_title", disconnect)
    with pytest.raises(cinema.Cancelled):
        wall.enrich(token)
    assert wall._data is None and not wall.items
    assert not wall.store.get_setting(cinema.CATALOG_KEY)


def test_scan_fetches_details_and_handles_runtime_mismatch_and_downtime(pair, monkeypatch):
    c, p = pair
    login(c, p)
    wall = c.app.state.quark.cinema

    def find(entry, cache):
        return candidate("tt100000" + str(entry["updated"]), entry["title"])

    def info(sid, kind):
        if sid == "tt1000003":
            raise ValueError("unavailable")
        return {"minutes": 100, "rating": "8.2", "info": "剧情"}

    monkeypatch.setattr(meta, "find_title", find)
    monkeypatch.setattr(catalog, "facts", info)
    token = publish(
        wall,
        movie("one", "长夜.1080p.mp4", updated=1, duration=10800),
        movie("two", "日落.4K.mp4", updated=2),
        movie("three", "孤岛.4K.mkv", updated=3),
    )
    wall.enrich(token)
    cards = wall.wall()["items"]
    assert [c["matched"] for c in cards] == [True, True, False]
    assert cards[1]["rating"] == "8.2" and cards[0]["rating"] == ""
    # An explicit choice is retained even if a provider has the wrong runtime.
    wall._select(wall.items[cards[2]["id"]], candidate(), manual=True)
    wall.enrich(token)
    assert wall.wall()["items"][2]["matched"]


def test_scan_stop_is_safe_and_disabling_online_takes_effect_before_rescan(pair, monkeypatch):
    c, p = pair
    login(c, p)
    wall = c.app.state.quark.cinema
    publish(wall)
    wall.status = {"state": "done"}
    original = wall.wall()["items"]
    started = threading.Event()
    finish = threading.Event()

    def slow(*args, **kwargs):
        started.set()
        finish.wait(3)
        return snapshot()

    monkeypatch.setattr(cinema, "scan", slow)
    c.post(BASE + "/scan", json={"config": {"auto": True, "online": False}})
    try:
        assert started.wait(2)
        assert not wall.wall()["online"]
        assert c.post(BASE + "/stop", json={}).json()["state"] == "stopped"
        assert wall.wall()["items"] == original
    finally:
        finish.set()
        wall.worker.join(2)
    assert not wall.worker.is_alive()
    restored = QuarkLibrary(c.app.state.store).cinema.wall()
    assert not restored["online"] and restored["items"] == original


def test_manual_choice_wins_over_inflight_metadata(pair, monkeypatch):
    c, p = pair
    login(c, p)
    wall = c.app.state.quark.cinema
    token = publish(wall)
    uid = next(iter(wall.items))
    selected = candidate("tt9811222", "The user choice")
    monkeypatch.setattr(meta, "search_options", lambda *_: [selected])

    def slow(_, cache):
        key = wall.options_for(uid, "Choice")["items"][0]["token"]
        wall.match(uid, key)
        return candidate()

    monkeypatch.setattr(meta, "find_title", slow)
    monkeypatch.setattr(catalog, "facts", lambda *_: {"rating": "2.0"})
    wall.enrich(token)
    item = wall.item(uid)
    assert item["subject"] == selected["subject"] and item["manual"] and not item["extra"]


def test_auto_matching_uses_only_clean_titles_and_cached_searches(monkeypatch):
    seen = []

    def lookup(title, kind):
        seen.append((title, kind))
        return [candidate()]

    monkeypatch.setattr(catalog, "catalog", lookup)
    monkeypatch.setattr(catalog, "verify", lambda *_: pytest.fail("year is sufficient"))
    entry = recognize([movie(path=["偏好目录"], name="片名.2022.1080p.HDR.WEB-DL.mkv")])[0]
    cache = {}
    for _ in range(2):
        assert meta.find_title(entry, cache)["subject"] == SID
    assert seen == [("片名", "movie")]


def test_no_arbitrary_urls_or_active_poster_content():
    for data in (b"", b"<svg/>", b"<html>not a picture</html>", b"RIFF0000WAVE"):
        with pytest.raises(ValueError):
            cinema._kind(data)
    assert cinema._kind(b"RIFF0000WEBP") == "image/webp"
    assert cinema._kind(b"\x89PNG\r\n\x1a\n") == "image/png"
    assert catalog.facts("https://example.org", "movie") == {}
    assert meta.details("../../") == {}
