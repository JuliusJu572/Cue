"""Regression coverage using synthetic directories, sessions and media only."""

from pathlib import Path

import httpx
import pytest
from test_quark import COOKIE, login
from test_quark import pair as pair
from test_quark_cinema import BASE, FAKE_IMAGE, candidate, folder, movie, publish

from cinebridge import quark, quark_cinema, quark_metadata, quark_scan
from cinebridge import quark_organize as moves
from cinebridge.core import Store
from cinebridge.quark_routes import QuarkLibrary
from cinebridge.quark_titles import clean, recognize


@pytest.mark.parametrize(
    ("name", "group"),
    [
        ("纪录片", "documentary"),
        ("记录片", "documentary"),
        ("Documentaries", "documentary"),
        ("B站UP主", "creator"),
        ("B站 UP 主付费视频", "creator"),
        ("充电视频", "creator"),
        ("bilibili", "creator"),
        ("我的相册", ""),
        ("动画电影", "movie"),
        ("UP主的充电视频", "creator"),
        ("我的学习资料", ""),
        ("付费账单", ""),
        ("B站收藏", "creator"),
    ],
)
def test_named_sources(name, group):
    assert quark_scan.family(name) == group


def test_discovery_keeps_creator_subtrees_private_and_recognizes_episodic_documentaries():
    folders = {
        "0": [folder("all", "影视库"), folder("other", "相册")],
        "all": [folder("an", "动画"), folder("doc", "纪录片"), folder("up", "B站UP主")],
        "an": [folder("movie", "动画电影")],
        "movie": [movie("story", "山间小镇 (2022).mkv")],
        "doc": [folder("nature", "世界之窗"), movie("film", "光与影 (2023).mp4")],
        "nature": [movie("a", "01.mp4", duration=1800), movie("b", "02.mp4", duration=1800)],
        "up": [folder("artist", "影像社")],
        "artist": [movie("talk", "课程第一讲【影像社03】.mp4", duration=64)],
    }
    raw = quark_scan.scan(lambda fid, _: {"items": folders[fid], "has_more": False})
    assert raw["stats"]["videos"] == 5
    titles = {x["title"]: x for x in recognize(raw["files"])}
    assert titles["世界之窗"]["kind"] == "series"
    assert titles["光与影"]["kind"] == "movie" and titles["光与影"]["section"] == "documentary"
    assert titles["山间小镇"]["section"] == "animation"
    assert titles["影像社"]["section"] == "creator"
    assert titles["影像社"]["files"][0]["episode"] == 3
    assert quark_cinema.section({"kind": "movie", "extra": {"info": "传记 · 纪录片"}}) == "documentary"


def test_chinese_abbreviation_and_authoritative_named_folder():
    assert clean("恶G之家 S01-S21 1080P", True) == "恶搞之家"
    assert clean("恶搞恶G之家.1-21季.1080p", True) == "恶搞之家"
    rows = recognize([movie("ab", "《星H物语》中字.mp4", path=["星河物语 (2024)"])])
    assert rows[0]["title"] == "星河物语" and rows[0]["year"] == 2024
    assert clean("X战警.2000.1080p.mkv") == "X战警"


def test_numbering_uses_corroborated_releases_and_does_not_hide_conflicts():
    data = [
        movie("a", "E09.mkv", family="series", path=["青山", "第二季"], duration=2200),
        movie("b", "E10.mkv", family="series", path=["青山", "第二季"], duration=2000),
        movie("c", "S01E09.mkv", family="series", path=["青山", "第二季", "S02 HDR"], duration=2200),
        movie("d", "S01E10.mkv", family="series", path=["青山", "第二季", "S02 HDR"], duration=2000),
        movie("e", "S01E11.mkv", family="series", path=["青山", "第二季"], duration=2150),
        movie("f", "S03E11.mkv", family="series", path=["青山", "第三季"], duration=2150),
        movie("g", "圣诞特别篇.1080p.mkv", family="series", path=["青山"], duration=1500),
    ]
    [entry] = recognize(data)
    files = {v["fid"]: v for v in entry["files"]}
    assert files["a"]["season"] == files["c"]["season"] == files["d"]["season"] == 2
    assert files["e"]["season"] == 1 and files["e"]["checkSeasons"] == [3]
    assert files["g"]["season"] == 0 and "_season_hint" not in str(files)
    assert quark_cinema.summarize(entry, {})["episodes"] == 5


def clip(fid, name, **kw):
    return movie(fid, name, family="creator", path=["山野频道视频4K"], root_name="B站UP主", **kw)


def test_creator_titles_grouping_and_versions():
    rows = recognize(
        [
            clip("a", "【2025-01-01】【山野频道12】.mp4"),
            clip("b", "【2025-01-01】追踪雨林【山野频道12】.mp4"),
            clip("c", "【2025-01-01】海岛另一面【山野频道12】.mp4", duration=5500),
            clip("e", "山野频道-海风-4K.mp4"),
            clip("f", "海 风-山野频道-原画高码率.mp4"),
            clip("g", "磨坊【山野频道03】.mp4"),
        ]
    )
    assert len(rows) == 1
    entry = rows[0]
    assert entry["title"] == "山野频道" and entry["section"] == "creator"
    files = {f["fid"]: f for f in entry["files"]}
    assert files["a"]["topic"] == files["b"]["topic"] == "追踪雨林"
    assert files["a"]["slot"] == files["b"]["slot"] != files["c"]["slot"]
    assert files["e"]["slot"] == files["f"]["slot"]
    assert entry["files"][0]["episode"] == 3
    card = quark_cinema.summarize(entry, {})
    assert card["editions"] == 2 and card["episodes"] == 4 and card["versions"] == 6


def test_private_channels_stay_local_including_art_and_rename(pair, monkeypatch):
    c, p = pair
    login(c, p)
    library = c.app.state.quark.cinema

    def no_external(*_):
        pytest.fail("unexpected external lookup")

    monkeypatch.setattr(quark_metadata, "find_title", no_external)
    monkeypatch.setattr(quark_metadata, "search_options", no_external)
    monkeypatch.setattr(quark_cinema, "_details", no_external)
    monkeypatch.setattr(quark.Quark, "channel_thumbnail", lambda *_: FAKE_IMAGE)
    row = clip("my-local-clip", "充电视频：攀岩课【山野频道02】.mp4")
    library.enrich(publish(library, row), {"my-local-clip": "short-lived-private-thumbnail"})
    [card] = c.get(BASE).json()["items"]
    assert card["section"] == "creator" and card["art"]
    assert "my-local-clip" not in str(card) and "short-lived" not in str(card)
    url = BASE + "/item/" + card["id"]
    assert c.post(url + "/search", json={"title": "private"}).status_code == 400
    assert c.post(url + "/match", json={"token": ""}).status_code == 400
    assert c.post(url + "/info", json={}).json().get("info")
    assert not c.get(url).json()["online"]
    assert c.get("/api/quark/poster/" + card["art"]).content == FAKE_IMAGE
    library.enrich(publish(library, row, online=False))
    assert library.wall()["items"][0]["art"] == card["art"]


def test_match_migrates_when_directory_changes_and_cannot_cross_a_conflict(pair):
    c, p = pair
    login(c, p)
    library = c.app.state.quark.cinema
    publish(library, movie("old", "A name.2024.mp4"), movie("other", "Other name.2024.mp4"))
    first, second = library.items.values()
    library._select(first, candidate("tt1000001", year=2024), manual=True)
    library._select(second, candidate("tt1000002", year=2024), manual=True)
    collapsed = recognize([movie("old", "新名.2024.mp4"), movie("other", "新名.2024.mkv")])
    quark_cinema.carry_matches(collapsed, library.items)
    assert not collapsed[0].get("match")
    publish(library, movie("old", "新名.2024.mp4"))
    [entry] = library.items.values()
    assert entry["match"]["subject"] == "tt1000001" and entry["manual"]


def test_cdn_thumbnail_request_never_replays_credentials(monkeypatch):
    target = ["https://thumb-c-region.drive.quark.cn/path"]
    calls = []

    def mock(request):
        calls.append(request.url.host)
        if request.url.host == "drive-pc.quark.cn":
            assert COOKIE in request.headers["cookie"]
            return httpx.Response(302, headers={"Location": target[0]})
        assert "cookie" not in request.headers
        return httpx.Response(200, content=FAKE_IMAGE, headers={"Content-Type": "image/jpeg"})

    monkeypatch.setattr(quark, "transport", lambda: httpx.MockTransport(mock))
    client = quark.Quark({"__pus": COOKIE})
    assert client.channel_thumbnail("https://drive-pc.quark.cn/a") == FAKE_IMAGE
    target[0] = "https://example.com/unsafe"
    with pytest.raises(ValueError):
        client.channel_thumbnail("https://drive-pc.quark.cn/a")
    assert calls == ["drive-pc.quark.cn", "thumb-c-region.drive.quark.cn", "drive-pc.quark.cn"]


MANIFEST = "https://stream.quark.cn/folder/playlist?sig=private"
SAMPLE = b"#EXTM3U\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXT-X-TARGETDURATION:6\n#EXTINF:5.002,private\nchunk.ts?private=1\n#EXT-X-ENDLIST\n"


def test_local_hls_only_has_same_origin_segment_references(pair, monkeypatch):
    c, p = pair
    login(c, p)

    def provider(req):
        if req.url.path.endswith("/file/v2/play"):
            info = {"success": True, "codec": "h264", "format": "m3u8", "url": MANIFEST, "height": 720}
            return httpx.Response(
                200, json={"code": 0, "data": {"video_list": [dict(accessable=True, video_info=info)]}}
            )
        if req.url.path.endswith("playlist"):
            return httpx.Response(200, content=SAMPLE)
        if req.url.path.endswith("chunk.ts"):
            assert req.url.host == "stream.quark.cn" and req.url.params.get("private") == "1"
            return httpx.Response(200, content=b"media", headers={"set-cookie": "secret"})
        return p(req)

    monkeypatch.setattr(quark, "transport", lambda: httpx.MockTransport(provider))
    reply = c.post("/api/quark/play", json={"fid": "localvideo"}).json()
    assert reply["mime"] == quark.HLS and "private" not in str(reply)
    url = reply["url"]
    manifest = c.get(url)
    assert manifest.status_code == 200 and "private" not in manifest.text and "quark.cn" not in manifest.text
    keypath = url + "?part=0"
    assert keypath in manifest.text and c.get(keypath).content == b"media"
    assert "set-cookie" not in c.get(keypath).headers
    assert c.get(keypath + "&download=1").status_code == 403
    assert c.get(keypath, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert c.get(url + "?part=-1").status_code == 404 and c.get(url + "?part=1").status_code == 404
    c.delete("/api/quark")
    assert c.get(keypath).status_code == 401


@pytest.mark.parametrize(
    "unsupported",
    [
        b'#EXT-X-KEY:METHOD=AES-128,URI="not-supported"\nchunk.ts',
        b'#EXT-X-MAP:URI="local"\nchunk.ts',
        b"file:///etc/example",
        b"http://stream.quark.cn/a",
        b"https://other.example.org/segment",
        b"#EXT-X-STREAM-INF:BANDWIDTH=32000\nadaptive",
        b"#EXTINF:4,\nother.ts",
        b"chunk.ts\nextra.ts",
    ],
)
def test_hls_unsupported_sources_are_rejected(unsupported):
    with pytest.raises(ValueError):
        quark.parse_playlist(MANIFEST, SAMPLE.replace(b"chunk.ts?private=1", unsupported))


class Listing:
    def __init__(self):
        self.row = {"fid": "i", "kind": "video", "name": "Demo.mp4", "size": 98}
        self.files_by_id = {
            "0": [folder("in", "source"), folder("out", "output")],
            "in": [self.row],
            "out": [],
        }
        self.writes = 0

    def files(self, folder, _, page):
        values = self.files_by_id[folder]
        return {"items": values, "has_more": False, "total": len(values)}

    def _drive(self, path, body, error=None):
        assert path == "/file/move" and body["filelist"] == ["i"]
        self.writes += 1
        target = body["to_pdir_fid"]
        source = "in" if target == "out" else "out"
        self.files_by_id[target].append(self.files_by_id[source].pop())
        raise ValueError("lost response")


def test_move_checkpoint_and_restore_without_replay(tmp_path, monkeypatch):
    fake = Listing()
    store = Store(tmp_path)
    path = Path(tmp_path) / "journal.cue"
    journal = {
        "format": moves.FORMAT,
        "roots": fake.files_by_id["0"],
        "moves": [
            {"source": "in", "target": "out", "file": fake.row, "state": "verified"},
        ],
    }
    monkeypatch.setattr(moves.time, "sleep", lambda *_: None)
    events = []
    moves.transfer(
        fake, "in", "out", [fake.row], before=lambda: events.append(1), after=lambda: events.append(2)
    )
    assert events == [1, 2] and fake.writes == 1
    moves.checkpoint(store, path, journal)
    assert b"Demo.mp4" not in path.read_bytes() and moves.read_journal(store, path) == journal
    moves.restore(fake, store, path)
    assert fake.writes == 1
    monkeypatch.setattr("builtins.input", lambda *_: "确认还原")
    moves.restore(fake, store, path, apply=True)
    assert fake.writes == 2 and fake.files_by_id["in"] == [fake.row]
    moves.restore(fake, store, path, apply=True)
    assert fake.writes == 2
    path.write_bytes(b"tampered")
    with pytest.raises(ValueError):
        moves.read_journal(store, path)


def test_move_refuses_name_collisions_and_changed_files():
    fake = Listing()
    fake.files_by_id["out"].append(dict(fake.row, fid="different", name="DEMO.MP4"))
    with pytest.raises(ValueError, match="同名"):
        moves.transfer(fake, "in", "out", [fake.row], before=lambda: None, after=lambda: None)
    with pytest.raises(ValueError, match="变化"):
        moves.transfer(fake, "in", "out", [dict(fake.row, size=200)], before=lambda: None, after=lambda: None)
    assert not fake.writes


def test_private_annotation_sticks_to_editions_and_can_be_undone(pair):
    c, p = pair
    login(c, p)
    library = c.app.state.quark.cinema
    rows = [clip("e1", "【2025-05-02】【山野频道99】.mp4"), clip("e2", "【2025-05-02】【山野频道99】.mp4")]
    publish(library, *rows)
    [card] = library.wall()["items"]
    url = BASE + "/item/" + card["id"] + "/annotate"
    assert c.post(url, json=dict(fid="wrong", topic="本机调整")).status_code == 400
    assert c.post(url, json=dict(fid="e1", season=1, episode=99)).status_code == 400
    data = c.post(url, json=dict(fid="e1", topic="本机调整")).json()
    assert all(f["topic"] == "本机调整" and f["originalTopic"] == "2025-05-02" for f in data["files"])
    publish(library, *rows)
    loaded = QuarkLibrary(c.app.state.store).cinema.wall()["items"][0]
    assert "本机调整" in str(loaded["topics"])
    assert loaded["episodes"] == 1 and loaded["editions"] == 1
    restored = c.post(url, json=dict(fid="e2")).json()
    assert all(f["topic"] == "2025-05-02" and not f.get("adjusted") for f in restored["files"])


def test_number_correction_per_file_across_scans_and_reversal(pair):
    c, p = pair
    login(c, p)
    library = c.app.state.quark.cinema
    rows = [movie("e1", "海星.S02E03.mkv", family="series"), movie("e2", "海星.S03E03.mkv", family="series")]
    publish(library, *rows)
    [card] = library.wall()["items"]
    assert card["episodes"] == 2
    url = BASE + "/item/" + card["id"] + "/annotate"
    assert c.post(url, json=dict(fid="e2", topic="错误")).status_code == 400
    assert c.post(url, json=dict(fid="e2", season=2)).status_code == 400
    assert c.post(url, json=dict(fid="e2", season=2, episode=0)).status_code == 422
    result = c.post(url, json=dict(fid="e2", season=2, episode=3)).json()
    assert result["episodes"] == result["editions"] == 1 and len(result["files"]) == 2
    assert all("checkSeasons" not in f for f in result["files"])
    publish(library, *rows)
    files = QuarkLibrary(c.app.state.store).cinema.item(card["id"])["files"]
    assert next(f for f in files if f["fid"] == "e2")["originalPosition"] == [3, 3]
    assert c.post(url, json=dict(fid="e2")).json()["episodes"] == 2
    assert c.post(url, json=dict(fid="e2", season=0, episode=3)).json()["seasons"] == 1
    publish(library, rows[0], dict(rows[1], size=1_000_000_000))
    assert not any(f.get("adjusted") for f in library.item(card["id"])["files"])
