"""Synthetic captions, MP4 sample tables, and edition isolation."""

import json
import struct
import time

import httpx
import pytest
from test_quark import COOKIE, login
from test_quark import pair as pair
from test_quark_cinema import BASE, episode, movie, publish
from test_quark_playback import reply, variant

from cinebridge import quark
from cinebridge import quark_subtitles as cc
from cinebridge import quark_timed_text as timed
from cinebridge.quark_cinema import CAPTION_KEY

API = "/api/quark/"
TITLE = "Film.2025.2160p.WEB-DL.mkv"


@pytest.mark.parametrize(
    "a,b,expected",
    [
        (TITLE, "Film.2025.1080p.简体(1).srt", True),
        (TITLE, "Film.2024.1080p.简体.srt", False),
        (TITLE, "Film.2.2025.zh-CN.vtt", False),
        (TITLE, "Other.2025.2160p.srt", False),
        ("City.S02E01.4K.mkv", "City.S02E01.1080p.chs.eng.ass", True),
        ("City.S02E01.4K.mkv", "City.S02E02.1080p.chs.eng.ass", False),
        ("City.S02E01.4K.mkv", "City.S01E01.zh-Hant.srt", False),
        ("City.S02E01.4K.mkv", "Other.S02E01.zh-Hant.srt", False),
    ],
)
def test_match(a, b, expected):
    assert bool(cc.match(a, b)) is expected


def test_single_film_caption_and_copy_handling():
    assert not cc.match(TITLE, "简体.srt")
    assert cc.match(TITLE, "简体.srt", True)
    for lang in ("chs.eng", "zh-en", "中英双语", "简英", "繁英", "ENG&CHS"):
        assert cc.language(lang)[1] == "中英双语"
    assert cc.language("en")[0] == "en"
    assert cc.language("zh-CN")[0] == "zh-Hans"
    assert cc.language("zh-Hant")[0] == "zh-Hant"
    assert cc.HARD.search("电影.硬简中.mkv")


@pytest.mark.parametrize("legacy", [False, True])
def test_discover_bound_tracks_and_read_sidecars(pair, monkeypatch, legacy):
    c, provider = pair
    login(c, provider)
    video = dict(fid="film1", file_name=TITLE, file_type=1, pdir_fid="dir1")
    tracks = [
        dict(lang="en", url="https://media.quark.cn/subs/en.vtt?token=private"),
        dict(lang="de", url="https://evil.invalid/subtitle.srt"),
        dict(lang="zh", url="https://media.quark.cn/unknown.bin"),
        dict(lang="fr", url="https://media.quark.cn/private.srt", accessable=False),
        dict(lang="chi"),
    ]
    requests = []

    def subtitle(key, name, size=100):
        return dict(fid=key, file_name=name, file_type=1, size=size)

    def handle(req):
        requests.append(req.url.path)
        assert COOKIE in req.headers["cookie"]
        if req.url.path.endswith("/file/v2/play"):
            return reply({"file_name": TITLE, "video_list": [variant(720, subtitle_list=tracks)]})
        if req.url.path.endswith("/file/search"):
            assert legacy
            return reply({"list": [dict(video, fid="wrong", pdir_fid="bad"), video]})
        if req.url.path.endswith("/file/sort"):
            if req.url.params["pdir_fid"] == "subdir":
                return reply({"list": [subtitle("both", "Film.2025.chs.eng.ass")]})
            assert req.url.params["pdir_fid"] == "dir1"
            return reply(
                {
                    "list": [
                        video,
                        subtitle("clean", "Film.2025.1080p.简体.srt"),
                        subtitle("copy", "Film.2025.1080p.简体(1).srt"),
                        subtitle("huge", "Film.2025.简体.srt", cc.MAX_BYTES + 1),
                        subtitle("wrong", "Other.2025.英文.srt"),
                        {"dir": True, "fid": "subdir", "file_name": "字幕"},
                        {"dir": True, "fid": "unrelated", "file_name": "其他"},
                    ]
                }
            )
        if req.url.path.endswith("/file/download"):
            assert json.loads(req.content)["fids"] == ["clean"]
            return reply(
                [{"download_url": "https://dl.quark.cn/caption?token=private", "file_name": "test.srt"}]
            )
        if req.url.path == "/subs/en.vtt":
            return httpx.Response(200, content=b"WEBVTT")
        assert req.url.path == "/caption"
        return httpx.Response(200, content="简体测试".encode("gb18030"))

    monkeypatch.setattr(quark, "transport", lambda: httpx.MockTransport(handle))
    start = c.post(API + "play", json={"fid": "film1", **({} if legacy else {"parent": "dir1"})}).json()
    assert len(requests) == 1
    body = {"id": start["subtitles"]}
    read = API + "subtitles/read"
    assert c.post(read, json={**body, "track": 0}).status_code == 400
    r = c.post(API + "subtitles", json=body)
    assert r.is_success
    assert not any(x in r.text for x in ["quark.cn", "private", "unrelated", "clean", "fid", COOKIE])
    assert [(row["label"], row["source"]) for row in r.json()["tracks"]] == [
        ("中英双语", "folder"),
        ("简体中文", "folder"),
        ("英语", "stream"),
    ]
    n = len(requests)
    assert c.post(API + "subtitles", json=body).json() == r.json()
    assert len(requests) == n
    assert c.post(read, json={**body, "track": 1}).json()["text"] == "简体测试"
    assert c.post(read, json={**body, "track": 2}).json()["text"] == "WEBVTT"
    assert c.post(read, json={**body, "track": 3}).status_code == 400
    assert c.post(read, json={**body, "track": 24}).status_code == 422
    assert c.post(read, json={**body, "track": 0, "url": "https://evil.invalid"}).status_code == 422
    c.delete("/api/quark")
    assert c.post(read, json={**body, "track": 0}).status_code == 401


@pytest.mark.parametrize("body", ["中文字幕".encode("utf-16"), b"ab\x00cd", b"x" * 100])
def test_bounded_text_only(monkeypatch, body):
    monkeypatch.setattr(cc, "MAX_BYTES", 64)
    tracks = [cc.Track("captions.srt", "zh", "中文", 1, url="https://dl.quark.cn/cc.srt")]
    preview = cc.Captions("clip", "", "", tracks)
    preview.ready = True
    client = quark.Quark({}, pool=httpx.MockTransport(lambda req: httpx.Response(200, content=body)))
    if body.startswith((b"\xff\xfe", b"\xfe\xff")):
        assert preview.read(client, 0)["text"] == "中文字幕"
    else:
        with pytest.raises(ValueError):
            preview.read(client, 0)


def box(kind, data):
    return struct.pack(">I4s", 8 + len(data), kind) + data


def ints(*values):
    return struct.pack(f">{len(values)}I", *values)


def clip():
    head = box(b"ftyp", b"isom0000")
    media = bytearray()

    def track(code, lines):
        language = sum((ord(ch) - 96) << (10 - i * 5) for i, ch in enumerate(code))
        header = box(b"mdhd", ints(0, 0, 0, 1000, 3000, language << 16))
        handler = box(b"hdlr", ints(0, 0) + b"sbtl")
        offset = len(head) + 8 + len(media)
        entries = []
        for line in lines:
            data = line.encode()
            payload = struct.pack(">H", len(data)) + data
            entries.append(len(payload))
            media.extend(payload)
        n = len(lines)
        table = (
            box(b"stsd", ints(0, 1, 8) + b"tx3g")
            + box(b"stsz", ints(0, 0, n, *entries))
            + box(b"stts", ints(0, 1, n, 1000))
            + box(b"stsc", ints(0, 1, 1, n, 1))
            + box(b"stco", ints(0, 1, offset))
        )
        lead = box(b"edts", box(b"elst", ints(0, 2, 500, 0xFFFFFFFF, 65536, 3000, 0, 65536)))
        return box(b"trak", lead + box(b"mdia", header + handler + box(b"minf", box(b"stbl", table))))

    moov = box(b"mvhd", ints(0, 0, 0, 1000))
    moov += track("chi", ["短"])
    moov += track("chi", ["甲", "", "乙"])
    moov += track("eng", ["one", "two", ""])
    moov += track("fra", ["un", "deux"])
    return head + box(b"mdat", bytes(media)) + box(b"moov", moov)


def test_mp4_edit_offsets_missing_ranges_and_preference():
    data = clip()

    def read(at, size):
        return data[at : at + size]

    tracks = timed.index(read)
    assert timed.languages(read, 30) == {"zh", "en"}
    assert timed.languages(read, 6000) == set()  # signs-only in a feature-length film
    assert timed.cues(tracks, read, 0) == {
        "zh": [[0.5, 1.5, "甲"], [2.5, 3.5, "乙"]],
        "en": [[0.5, 1.5, "one"], [1.5, 2.5, "two"]],
    }
    assert timed.cues(tracks, read, 25) == {"zh": [], "en": []}
    assert timed.cues(tracks, lambda *_: None, 0) == {"zh": [], "en": []}
    assert timed.index(lambda *_: None) is None
    assert timed.index(lambda *_: b"\0" * 16) == {}
    assert timed.index(lambda *_: ints(32 * 1024 * 1024) + b"moov" + b"\0" * 8) == {}


def test_metadata_only_probe_finds_unlisted_english_and_requires_valid_ranges():
    data = clip()
    rows = [variant(540, streams={"subtitle_stream_list": [{"lang": "chi"}]})]
    ranges = []
    file = {"fid": "clip1", "name": TITLE, "duration": 30}
    valid = True

    def handle(req):
        if req.url.path.endswith("/file/v2/play"):
            return reply({"file_name": TITLE, "video_list": rows})
        if req.url.path.endswith("/file/search"):
            return reply({"list": []})
        assert req.url.host == "video.quark.cn"
        ranges.append(req.headers["range"])
        return httpx.Response(
            206,
            content=data,
            headers={
                "Content-Range": f"bytes 0-{len(data) - 1}/{len(data)}",
                "ETag": '"a"' if valid else 'W/"a"',
            },
        )

    client = quark.Quark({}, pool=httpx.MockTransport(handle))
    assert cc.edition_label(client, file, time.monotonic() + 3) == "中英双语"
    assert ranges == ["bytes=0-2047"]
    valid = False
    assert cc.edition_label(client, file, time.monotonic() + 3) == ""


def test_edition_probe_is_exact_private_and_does_not_change_progress(pair, monkeypatch):
    c, provider = pair
    login(c, provider)
    wall = c.app.state.quark.cinema
    publish(
        wall,
        movie("first"),
        movie("dual", size=750_000_000),
        movie("short", duration=5999),
        movie("low", height=720, width=1280),
        online=False,
    )
    item = c.get(BASE).json()["items"][0]
    path = BASE + "/item/" + item["id"]
    seen = []

    def label(_client, file, _deadline):
        seen.append(file["fid"])
        return "中英双语" if file["fid"] != "first" else "简体中文"

    monkeypatch.setattr(cc, "edition_label", label)
    before = c.post(path + "/progress", json=dict(fid="first", seconds=142, duration=6000, done=False)).json()
    route = path + "/subtitle-versions"
    assert c.post(route, json={"fid": "unknown"}).status_code == 400
    assert c.post(route, json={"fid": "short"}).json() == {"fid": "short", "labels": {}}
    assert c.post(route, json={"fid": "low"}).json() == {"fid": "low", "labels": {}}
    result = c.post(route, json={"fid": "first"}).json()
    assert result == {"fid": "dual", "labels": {"first": "简体中文", "dual": "中英双语"}}
    assert c.post(route, json={"fid": "first"}).json() == result
    assert seen == ["first", "dual"]
    assert wall.history == {"first": before}
    cache = wall.store.get_setting(CAPTION_KEY)
    assert cache and "dual" not in cache and "中英" not in cache
    c.delete("/api/quark")
    assert not wall.store.get_setting(CAPTION_KEY)
    assert not wall.captions


def test_never_cross_episode_or_season(pair, monkeypatch):
    c, provider = pair
    login(c, provider)
    wall = c.app.state.quark.cinema
    publish(
        wall,
        episode("base", "City.S01E03.mp4"),
        episode("next", "City.S01E04.mp4"),
        episode("other", "City.S02E03.mp4"),
        online=False,
    )
    monkeypatch.setattr(cc, "edition_label", lambda *_: pytest.fail("unrelated episode was probed"))
    for row in c.get(BASE).json()["items"]:
        item = wall.item(row["id"])
        for f in item["files"]:
            assert wall.subtitle_versions(row["id"], f["fid"]) == {"fid": f["fid"], "labels": {}}


def test_more_than_four_versions_resume_probes_instead_of_repeating_them(pair, monkeypatch):
    c, provider = pair
    login(c, provider)
    wall = c.app.state.quark.cinema
    publish(wall, *(movie(f"copy{n}", size=800_000_000 - n) for n in range(6)), online=False)
    uid = c.get(BASE).json()["items"][0]["id"]
    order = [row["fid"] for row in wall.item(uid)["files"]]
    assert len(order) == 6
    seen = []

    def label(_client, file, _deadline):
        seen.append(file["fid"])
        return "中英双语" if file["fid"] == order[-1] else "中文"

    monkeypatch.setattr(cc, "edition_label", label)
    assert wall.subtitle_versions(uid, order[0])["fid"] == order[0]
    assert seen == order[:4]
    assert wall.subtitle_versions(uid, order[0])["fid"] == order[-1]
    assert wall.subtitle_versions(uid, order[0])["fid"] == order[-1]
    assert seen == order


def test_edition_check_cannot_restore_state_after_logout(pair, monkeypatch):
    c, provider = pair
    login(c, provider)
    wall = c.app.state.quark.cinema
    publish(wall, movie("first"), movie("second", size=700_000_000), online=False)
    uid = c.get(BASE).json()["items"][0]["id"]

    def disconnect(*_):
        wall.library.reset()
        return "中英双语"

    monkeypatch.setattr(cc, "edition_label", disconnect)
    check = c.post(BASE + "/item/" + uid + "/subtitle-versions", json={"fid": "first"})
    assert check.status_code == 401
    assert not wall.captions and not wall.store.get_setting(CAPTION_KEY)
