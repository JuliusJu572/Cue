"""Season scores and posters are separate from episodes, matches and the public gateway."""

import json
import threading
from datetime import datetime, timezone

import httpx
import pytest
from bs4 import BeautifulSoup
from test_quark import login
from test_quark import pair as pair
from test_quark_cinema import BASE, FAKE_IMAGE, SID, candidate, episode, publish

from cinebridge import quark_metadata as meta
from cinebridge import quark_season_reviews as reviews
from cinebridge import quark_seasons as seasons
from cinebridge import quark_sources as sources
from cinebridge.quark_routes import QuarkLibrary

TITLE = "海上来信"
HIT = {**candidate(title=TITLE, kind="series", year=2019), "original": "Postcards"}
IMG = "https://static.tvmaze.com/uploads/images/medium_portrait/15/100.jpg"
FIXED = datetime(2024, 1, 4, tzinfo=timezone.utc)


def tv():
    return {
        "id": 25,
        "externals": {"imdb": SID},
        "network": {"country": {"code": "US"}},
        "_embedded": {
            "seasons": [
                {"number": 1, "premiereDate": "2019-05-05", "image": {"medium": IMG}},
                {"number": 2, "premiereDate": "2020-06-01", "image": {"medium": IMG.replace("100", "101")}},
                {"number": 3, "premiereDate": "2021-06-01", "image": {"medium": IMG.replace("100", "102")}},
            ],
            "episodes": [
                {"season": 1, "number": 1, "airdate": "2019-05-05", "rating": {"average": 3.7}},
                {"season": 1, "number": 2, "airdate": "2019-05-12", "rating": {"average": 2.1}},
                {"season": 1, "number": 3, "airstamp": "2099-01-01T00:00:00Z", "rating": {"average": 9.7}},
                {"season": 1, "number": None, "airdate": "2019-02-01"},
                {"season": 0, "number": 1, "airdate": "2019-01-01"},
                {"season": 2, "number": 1, "airstamp": "2020-06-01T11:11:11-01:00"},
            ],
        },
    }


def names():
    return [
        {
            "title": TITLE + " 第一季",
            "original": "Postcards",
            "subject": "123",
            "year": 2019,
            "rating": "8.1",
        },
        {
            "title": TITLE + " 第二季",
            "original": "Postcards",
            "subject": "124",
            "year": 2020,
            "rating": "9.3",
        },
        {
            "title": TITLE + " 第二季",
            "original": "Postcards",
            "subject": "125",
            "year": 1995,
            "rating": "4.4",
        },
    ]


def test_public_series_page_only_separate_tv_subjects_and_safe_poster_urls():
    def result(kind="电视剧", path="https://movie.douban.com/subject/123/", rating="8.1"):
        link = "https://www.douban.com/link2/?type=search&amp;url=" + path
        return f'''<div class="result">
        <div class="pic"><a title="Postcards" href="{link}"><img src="https://img9.doubanio.com/view/photo/s_ratio_poster/public/p1.jpg"></a></div>
        <div class="title"><h3><span>[{kind}]</span><a href="{link}">海上来信 第一季</a></h3>
        <span class="rating_nums">{rating}</span><span class="subject-cast">原名:Postcards / 导演 / 2019</span></div></div>'''

    data = (
        result()
        + result(kind="电影")
        + result(path="https://invalid.test/subject/999/")
        + result(rating="1000")
    )
    rows = meta.parse_series_page(data.encode())
    assert len(rows) == 2
    assert rows[0] == {
        **names()[0],
        "cover": "https://img9.doubanio.com/view/photo/m_ratio_poster/public/p1.jpg",
    }
    assert not rows[1]["rating"]
    assert meta.series_page("https://invalid.test/private") == []


def test_skip_remakes_specials_future_and_all_episode_scorings():
    rows = seasons.parse_show(tv(), SID, 25, [1, 2], {}, FIXED)
    assert list(rows) == ["1", "2"]
    assert rows["1"]["aired"] == [1, 2] and rows["2"]["aired"] == [1]
    assert all("rating" not in v for v in rows.values())
    assert rows["1"]["art"] != rows["2"]["art"]
    assert seasons.parse_show(tv(), SID, 25, [1, 2], rows, FIXED) == rows
    assert seasons._pick(names(), HIT, 2, 2020)["subject"] == "124"
    assert not seasons._pick(names(), HIT, 2, 2019)
    assert not seasons._pick([*names(), names()[1] | {"subject": "998"}], HIT, 2, 2020)
    with pytest.raises(ValueError):
        seasons.parse_show(tv(), "tt1111111", 25, [1], {}, FIXED)
    with pytest.raises(ValueError):
        seasons.parse_show(tv(), SID, 26, [1], {}, FIXED)


def test_split_local_part_can_have_independent_poster_but_no_invented_tail():
    show = tv()
    show["_embedded"]["seasons"] = show["_embedded"]["seasons"][:1]
    rows = seasons.parse_show(show, SID, 25, [1, 2], {}, FIXED)
    assert rows["2"]["aired"] == []
    choices = [names()[0], names()[1] | {"cover": "https://img9.doubanio.com/p.jpg"}]
    assert seasons._season_data(HIT, rows, choices, 2, rows["2"])["rating"] == "9.3"
    assert not seasons._season_data(HIT, rows, choices[1:], 2, rows["2"])


def test_approved_artwork_paths_and_no_external_redirects(monkeypatch):
    seen = []

    def send(request):
        seen.append(request.url.host)
        assert "cookie" not in request.headers and "authorization" not in request.headers
        return httpx.Response(301, headers={"location": "https://invalid.test/shows/25"})

    monkeypatch.setattr(sources.httpx, "HTTPTransport", lambda **kwargs: httpx.MockTransport(send))
    with pytest.raises(ValueError):
        sources._get(sources.MAZE + "/lookup/shows?imdb=" + SID)
    for url in (IMG + "?p=1", IMG.replace("static.", "notstatic."), IMG.replace("100.jpg", "evil.svg")):
        with pytest.raises(ValueError):
            sources._get(url, picture=True)
    assert seen == ["api.tvmaze.com"]
    assert reviews.PATH.fullmatch("/tv/postcards/s02")
    for invalid in ("//invalid.test/tv/test", "/tv/../test", "/tv/private?query=1", "/tv/a/s1/e01"):
        with pytest.raises(ValueError):
            reviews._page(invalid)


def test_rt_fallback_only_reads_validated_season_audience_rating(monkeypatch):
    ref = "/tv/postcards/s03"
    show = {
        "@type": "TVSeries",
        "name": "Postcards",
        "url": reviews.ORIGIN + "/tv/postcards",
        "dateCreated": "2019-01-01",
    }
    season = {
        "@type": "TVSeason",
        "url": reviews.ORIGIN + ref,
        "partOfSeries": show,
        "dateCreated": "2020-05-05",
        "name": "Island",
    }

    def page(path):
        data = season if path == ref else show
        scores = {
            "audienceScore": {"averageRating": "4.4", "bandedRatingCount": "500+ Ratings"},
            "hideAudienceScore": False,
            "criticsScore": {"averageRating": "5.8"},
        }
        return BeautifulSoup(
            f'''<script type="application/ld+json">{json.dumps(data)}</script>
          <tile-season href="{ref}"><span slot="title">Island</span><span slot="air-date">May 2020</span></tile-season>
          <script id="media-scorecard-json">{json.dumps(scores)}</script>''',
            "html.parser",
        )

    monkeypatch.setattr(reviews, "_page", page)
    data = {
        "entries": {"1": {"year": 2019, "rating": "8.1"}, "2": {"year": 2020, "name": "Postcards: Island"}}
    }
    result = dict(reviews.season_scores(HIT, data, lambda: True))
    assert list(result) == ["2"] and result["2"]["rtRating"] == "4.4"
    assert result["2"]["rt"] == ref
    season["dateCreated"] = "2021-01-01"
    assert not list(reviews.season_scores(HIT, data, lambda: True))
    assert not list(reviews.season_scores(HIT, data, lambda: False))


def fixture(pair, monkeypatch):
    c, p = pair
    login(c, p)
    wall = c.app.state.quark.cinema
    files = [
        episode("private" + str(sn), f"媒体编号.S0{sn}E01.mkv", path=[TITLE], size=500_000_000 + sn)
        for sn in (1, 2)
    ]
    monkeypatch.setattr(meta, "find_title", lambda *_: dict(HIT))
    monkeypatch.setattr(sources, "facts", lambda *args: dict(info="剧情", rating="8.6"))
    monkeypatch.setattr(meta, "series_page", lambda title: names())
    wall.enrich(publish(wall, *files))
    [item] = wall.wall()["items"]
    return c, wall, item["id"], files


def test_encrypted_season_cache_background_work_and_offline_rescan(pair, monkeypatch, tmp_path):
    c, wall, uid, files = fixture(pair, monkeypatch)
    seen = []

    def provider(url, *, picture=False):
        seen.append(url)
        if picture:
            assert url == IMG
            return FAKE_IMAGE
        if url.endswith("imdb=" + SID):
            return {"id": 25}
        assert url == sources.MAZE + "/shows/25?embed[]=seasons&embed[]=episodes"
        return tv()

    monkeypatch.setattr(sources, "_get", provider)
    path = BASE + "/item/" + uid
    assert c.get(path).json()["seasonsDue"]
    assert c.post(path + "/seasons", json={}, headers={"sec-fetch-site": "cross-site"}).status_code == 403
    with wall.lock:
        assert wall.seasons.load(uid)["seasonsBusy"]
        worker = wall.seasons.jobs[uid]
        assert wall.seasons.load(uid)["seasonsBusy"] and worker is wall.seasons.jobs[uid]
    worker.join(3)
    assert not worker.is_alive()
    r = c.post(path + "/seasons", json={})
    assert r.is_success and not r.json()["seasonsDue"] and not r.json()["seasonsBusy"]
    assert "static.tvmaze" not in r.text and "private" not in r.text and "3.7" not in r.text
    detail = c.get(path).json()
    assert detail["gaps"] == {"1": [2]} and detail["missing"] == 1
    assert detail["rating"] == "8.6"
    assert {k: v["rating"] for k, v in detail["seasonInfo"].items()} == {"1": "8.1", "2": "9.3"}
    ref = detail["seasonInfo"]["1"]["art"]
    assert c.get("/api/quark/poster/" + ref).content == FAKE_IMAGE
    assert len(seen) == 3
    publish(wall, *files, online=False)
    assert not wall.seasons.load(uid)["seasonsBusy"]
    fresh = QuarkLibrary(c.app.state.store).cinema
    assert fresh.poster(ref)[0] == FAKE_IMAGE and len(seen) == 3
    for db in tmp_path.glob("cinebridge.db*"):
        assert IMG.encode() not in db.read_bytes() and FAKE_IMAGE not in db.read_bytes()
    wall.match(uid, "")
    assert wall.item(uid)["seasonInfo"] == {}
    assert c.get("/api/quark/poster/" + ref).status_code == 404


def test_abandon_pending_season_request_after_correction(pair, monkeypatch):
    _, wall, uid, _ = fixture(pair, monkeypatch)
    started, release = threading.Event(), threading.Event()

    def slow(*args):
        started.set()
        release.wait(4)
        return {"tvmaze": 25, "numbers": [1, 2], "entries": {"1": {"year": 2019}}}

    monkeypatch.setattr(seasons, "fetch", slow)
    wall.seasons.load(uid)
    assert started.wait(1)
    worker = wall.seasons.jobs[uid]
    wall.match(uid, "")
    release.set()
    worker.join(2)
    assert not worker.is_alive()
    assert not wall.item(uid)["tvmaze"] and not wall.item(uid)["seasonInfo"]


def test_show_rating_fallback_keeps_its_source_and_never_uses_episodes(pair, monkeypatch):
    c, wall, uid, _ = fixture(pair, monkeypatch)
    data = tv()
    data["rating"] = {"average": 6.7}
    monkeypatch.setattr(sources, "_get", lambda url: {"id": 25} if "lookup" in url else data)
    item = wall.items[uid]
    item["extra"]["rating"] = ""
    with wall.lock:
        wall.seasons.load(uid)
        worker = wall.seasons.jobs[uid]
    worker.join(4)
    assert not worker.is_alive()
    path = BASE + "/item/" + uid
    d = c.post(path + "/seasons", json={}).json()
    assert d["rating"] == "6.7" and d["ratingSource"] == "TVmaze"
    assert d["seasonInfo"]["1"]["rating"] == "8.1"
    assert wall.wall()["items"][0]["rating"] == "6.7"
    item["extra"]["rating"] = "8.2"
    primary = c.get(path).json()
    assert primary["rating"] == "8.2" and primary["ratingSource"] == "IMDb"
    for invalid in ({"average": "72"}, {"average": 0}, None, "unknown"):
        data["rating"] = invalid
        assert seasons.fetch(HIT, [1], {}, lambda: True)["tvmazeRating"] == ""


def test_named_limited_series_is_a_season_only_on_its_validated_first_season_page():
    doc = BeautifulSoup(
        '<tile-season href="/tv/postcards/s01"><span slot="air-date">Apr 2019</span>'
        '<span slot="title">Limited Series</span></tile-season>',
        "html.parser",
    )
    identify = reviews._season_path
    assert identify(doc, "/tv/postcards", 1, {"year": 2019}) == ("/tv/postcards/s01", "limitedseries")
    assert not identify(doc, "/tv/postcards", 2, {"year": 2019})
    assert not identify(doc, "/tv/postcards", 1, {"year": 2022})
    assert not identify(doc, "/tv/other", 1, {"year": 2019})


def test_portrait_replaces_episode_still_and_survives_catalog_refresh(monkeypatch):
    show = tv()
    parts = show["_embedded"]
    parts["seasons"][0].pop("image")
    still = IMG.replace("medium_portrait", "medium_landscape")
    parts["episodes"][0]["image"] = {"medium": still}
    rows = seasons.parse_show(show, SID, 25, [1, 2], {}, FIXED)
    row = rows["1"]
    assert row["landscape"] and row["images"] == [still]
    img = "https://img9.doubanio.com/view/photo/m_ratio_poster/public/p11.jpg"
    row.update(douban="123", rating="8.1", scored=4102444800)
    rows["2"].update(douban="124", rating="9.3", scored=4102444800)
    monkeypatch.setattr(meta, "series_page", lambda title: [names()[0] | {"cover": img}])
    update = dict(seasons.scores(HIT, {"entries": rows}, lambda: True))
    assert list(update) == ["1"]
    row.update(update["1"])
    assert row["doubanArt"] and not row.get("landscape")
    assert row["images"] == [img, still]
    previous = row["art"]
    refreshed = seasons.parse_show(show, SID, 25, [1, 2], rows, FIXED)
    assert refreshed["1"]["art"] == previous
    assert not refreshed["1"].get("landscape")
    assert refreshed["1"]["images"][0] == img
    assert seasons._card({"images": [img]}) == {"doubanArt": True}
    # Do not carry a previous matching decision across a changed premiere.
    parts["seasons"][0]["premiereDate"] = "2023-01-01"
    different = seasons.parse_show(show, SID, 25, [1, 2], rows, FIXED)
    assert different["1"]["art"] != previous and different["1"]["landscape"]
    assert not different["1"].get("rating")


def test_square_source_uses_a_separate_portrait_even_if_catalog_calls_it_portrait():
    # Header only. A misleading frame marker in an app segment is not the real image size.
    app = b"\xff\xe0\x00\x0a\xff\xc0\x00\x08\x08\x00\x01\x00"

    def header(w, h):
        return (
            b"\xff\xd8"
            + app
            + b"\xff\xc2\x00\x08\x08"
            + h.to_bytes(2, "big")
            + w.to_bytes(2, "big")
            + b"\x03"
        )

    assert seasons._wide_image(header(400, 400))
    assert seasons._wide_image(header(480, 320))
    for raw in (header(210, 295), header(400, 400)[:-1], b"", b"\xff\xd8\xff\xe0\x00\x00"):
        assert not seasons._wide_image(raw)
    show = tv()
    rows = seasons.parse_show(show, SID, 25, [1], {}, FIXED)
    first = rows["1"]
    first.update(douban="123", rating="9.1")
    seasons.check_shape(first, header(400, 400))
    assert first["landscape"] and first["retryPortrait"]
    cover = "https://img9.doubanio.com/view/photo/m_ratio_poster/public/p1.jpg"
    first.update(seasons._season_data(HIT, rows, [dict(names()[0], cover=cover)], 1, first))
    assert first["images"] == [cover, IMG]
    refreshed = seasons.parse_show(show, SID, 25, [1], rows, FIXED)
    assert refreshed["1"]["art"] == first["art"] and refreshed["1"]["images"][0] == cover
    assert not refreshed["1"].get("landscape") and not refreshed["1"].get("retryPortrait")
    # A new, dedicated portrait supersedes a replacement for the older square image.
    show["_embedded"]["seasons"][0]["image"]["medium"] = IMG.replace("100", "500")
    newer = seasons.parse_show(show, SID, 25, [1], refreshed, FIXED)
    assert newer["1"]["images"][0].endswith("/500.jpg")
