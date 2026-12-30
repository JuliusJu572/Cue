"""Alternate layouts, public metadata IDs and stable multi-part discovery."""

import time

from test_quark import login
from test_quark import pair as pair
from test_quark_cinema import BASE, SID, candidate, folder, movie, publish

from cinebridge import quark_tags as tags
from cinebridge.quark_collections import facets, groups
from cinebridge.quark_scan import scan
from cinebridge.quark_titles import recognize


def tree(graph, **options):
    requests = []

    def listing(fid, page):
        assert page == 1
        requests.append(fid)
        return {"items": graph[fid], "has_more": False}

    return scan(listing, **options), requests


def test_loose_root_inbox_and_nonstandard_names():
    result, requests = tree(
        {
            "0": [
                folder("a", "周末"),
                folder("b", "夸克网盘转存"),
                folder("c", "私人相册"),
                movie("x", "Open.Water.2021.1080p.WEB-DL.mkv"),
                movie("v", "IMG_2001.mov"),
            ],
            "a": [movie("a1", "Coffee.Story.2022.1080p.mkv"), folder("personal", "工作资料")],
            "b": [movie("b1", "Another.Show.S02E03.720p.mp4"), movie("b2", "Rainy Walk.mp4")],
        }
    )
    assert set(requests) == {"0", "a", "b"}
    assert {f["fid"] for f in result["files"]} == {"x", "a1", "b1", "b2"}
    by_fid = {f["fid"]: e for e in recognize(result["files"]) for f in e["files"]}
    assert by_fid["b1"]["kind"] == "series" and by_fid["b1"]["files"][0]["episode"] == 3
    assert by_fid["b2"]["local_only"]
    assert not by_fid["x"].get("local_only")


def test_pinned_folder_wins_and_empty_named_roots_fall_back():
    graph = {
        "0": [folder("movies", "电影"), folder("other", "My unusual folder")],
        "movies": [],
        "other": [movie()],
    }
    snap, _ = tree(graph)
    assert len(snap["files"]) == 1
    graph["movies"] = [movie("two")]
    snap, calls = tree(
        graph, pinned=[{"name": "My unusual folder", "folder": "other", "kind": "documentary"}]
    )
    assert len(snap["files"]) == 2 and calls.count("other") == 1
    assert snap["files"][0]["family"] == "documentary"
    snap, calls = tree(graph, roots=[{"name": "电影", "folder": "movies", "kind": "movie"}])
    assert calls == ["movies"] and len(snap["files"]) == 1


def test_nested_creator_and_series_not_flattened():
    snap, _ = tree(
        {
            "0": [folder("media", "Media")],
            "media": [folder("up", "B站UP主"), folder("ani", "动画剧集")],
            "up": [folder("author", "示例作者")],
            "author": [movie("v1", "2025-07-01 测试选题【示例作者01】.mp4")],
            "ani": [movie("ep1", "示例动画.S03E05.mkv")],
        }
    )
    result = recognize(snap["files"])
    assert any(e["title"] == "示例作者" and e["section"] == "creator" for e in result)
    assert any(e["kind"] == "series" and e["files"][0]["season"] == 3 for e in result)


def card(title, year=2001, **kw):
    return dict(
        {
            "id": str(year) + title,
            "title": title,
            "year": year,
            "shelf": "movie",
            "directors": [],
            "matched": True,
        },
        **kw,
    )


def test_singles_and_same_name_remakes_do_not_form_franchises():
    rows = [
        card("Red"),
        card("Red", 2002),
        card("Red 2", matched=False),
        card("Red 3", shelf="series"),
        card("Solo"),
    ]
    assert groups(rows) == []


def test_proven_series_and_directors_have_independent_order():
    f = {"id": "Q1234", "title": "示例电影系列"}
    rows = [
        card("陌生故事", 2018, franchise=f),
        card("起点", 2003, franchise=f),
        card("群星3：重逢", 2010),
        card("群星2：暗流", 2010),
        card("群星", 1999),
    ]
    for row in rows:
        row["directors"] = ["测试导演"]
    sets = groups(rows)
    assert len(sets) == 3
    assert sets == groups(list(reversed(rows)))
    assert sets[0]["title"] == "群星系列" and sets[0]["members"] == [r["id"] for r in rows[2:][::-1]]
    assert sets[1]["title"] == "示例系列" and sets[1]["members"] == [rows[1]["id"], rows[0]["id"]]
    assert sets[2]["type"] == "director" and len(sets[2]["members"]) == 5


def test_distinct_language_titles_and_manual_tags():
    e = {
        "kind": "series",
        "extra": {"info": "动画 · 惊悚", "director": "Makoto Shinkai"},
        "tags": {"languages": ["中文", "粤语"]},
    }
    value = facets(e, "animation")
    assert value["shelf"] == "series" and value["directors"] == ["新海诚"]
    assert value["languages"] == ["中文", "粤语"] and value["genres"] == ["动画", "惊悚"]
    e["custom_tags"] = {"languages": ["西班牙语"], "genres": ["喜剧"]}
    assert facets(e, "animation")["genres"] == ["喜剧"]
    assert tags.language_names("de", "German") == ["德语"]
    assert tags.language_names("", "广州话") == ["中文", "粤语"]
    assert tags.language_names("", "<script>") == []


def binding(**values):
    return {k: {"value": v} for k, v in values.items()}


def test_public_id_only_tag_resolution_ignores_list_pages_and_untrusted_labels(monkeypatch):
    queries = []

    def public(query):
        queries.append(query)
        if "wdt:P31" in query:
            return [binding(item="Q101", type="Q24856"), binding(item="Q102", type="Q13406463")]
        if "SERVICE" in query:
            return [
                binding(item="Q10", itemLabel="德语", code="de"),
                binding(item="Q11", itemLabel="犯罪片"),
                binding(item="Q101", itemLabel="远行系列"),
                binding(item="Q102", itemLabel="所有电影"),
            ]
        uid = SID if "P345" in query else "1234567"
        return [
            binding(id=uid, work="Q555", lang="Q10", genre="Q11", series="Q101" if uid == SID else "Q102"),
            binding(id=uid, work="Q555", lang="malformed/other", genre="Q11"),
        ]

    monkeypatch.setattr(tags, "_rows", public)
    assert tags.fetch(["tt1234567 } } VALUES"]) == {} and not queries
    entries = [
        {"match": {"subject": SID}, "title": "私有片库测试"},
        {"match": {"subject": SID}},
        {"match": {"subject": "1234567"}},
        {"section": "creator", "match": {"subject": "tt7654321"}},
    ]
    assert tags.pending(entries) == [SID, "1234567"]
    result = tags.fetch(tags.pending(entries))
    assert result[SID]["work"] == "Q555" and result[SID]["languages"] == ["德语"]
    assert result[SID]["genres"] == ["犯罪"] and result[SID]["series"]["id"] == "Q101"
    assert "series" not in result["1234567"]
    assert not any("私有" in q or "tt7654321" in q or "malformed" in q for q in queries)
    assert tags.pending([{**entries[0], "tags": result[SID]}]) == []


def test_manual_tags_and_progress_survive_a_move_and_offline_mode(pair, monkeypatch):
    c, p = pair
    login(c, p)
    wall = c.app.state.quark.cinema
    publish(wall)
    item = next(iter(wall.items.values()))
    wall._select(item, candidate())
    calls = []

    def fake(ids):
        calls.append(ids)
        return {SID: {"languages": ["德语"], "checked": int(time.time()), "work": "Q222"}}

    monkeypatch.setattr(tags, "fetch", fake)
    assert c.post(BASE + "/tags").is_success and calls == [[SID]]
    url = BASE + "/item/" + item["id"]
    assert c.get(url).json()["languages"] == ["德语"]
    assert c.post(url + "/tags", json={"languages": ["<img>"]}).status_code == 422
    assert c.post(url + "/tags", json={"genres": ["悬疑", "悬疑"], "languages": ["英语"]}).is_success
    wall.progress(item["id"], "clip1", 12, 120, False)
    publish(wall, movie(path=["已移动"]), online=False)
    info = wall.wall()["items"][0]
    assert info["genres"] == ["悬疑"] and info["languages"] == ["英语"] and info["last"]
    assert c.post(BASE + "/tags").is_success and len(calls) == 1
    assert wall.item(info["id"])["files"][0]["progress"]["at"] == 12
    reset = c.post(BASE + "/item/" + info["id"] + "/tags", json={})
    assert reset.json()["languages"] == ["德语"]


def test_online_lookup_failure_backs_off_without_destroying_saved_tags(pair, monkeypatch):
    c, p = pair
    login(c, p)
    wall = c.app.state.quark.cinema
    publish(wall)
    e = next(iter(wall.items.values()))
    wall._select(e, candidate())
    e["tags"] = {"checked": 0, "languages": ["法语"]}

    def unavailable(ids):
        raise ValueError("unavailable")

    monkeypatch.setattr(tags, "fetch", unavailable)
    assert wall.tag_batch()["unavailable"]
    assert not wall.wall()["tagsDue"] and wall.wall()["items"][0]["languages"] == ["法语"]
