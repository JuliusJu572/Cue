"""Public-channel indexing and import boundaries, with only synthetic messages."""

import contextlib
import threading
import time

import httpx
import pytest
from test_quark import COOKIE, SHARE, login
from test_quark import pair as pair

from cinebridge import quark_channel as feed

ROOT = "/api/quark/channel/"
NAME = "Example_Channel"


def message(n, body, name=NAME, day="2021-03-10"):
    return (
        f'<div class="tgme_widget_message" data-post="{name}/{n}">'
        f'<div class="tgme_widget_message_text">{body}</div>'
        f'<time datetime="{day}T00:20"></time></div>'
    )


def page(ids, name=NAME, more=False):
    entries = "".join(message(n, f"第 {n} 期 合成纪录短片<br>{SHARE}", name) for n in ids)
    if more:
        entries += f'<a class="tme_messages_more" href="/s/{name}?before={min(ids)}"></a>'
    return feed.parse_page(entries, name)


def done(channel):
    until = time.monotonic() + 2
    while channel.running and time.monotonic() < until:
        time.sleep(0.005)
    status = channel.status()
    assert not status["running"] and not status["error"]


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(feed, "_public_client", contextlib.nullcontext)
    monkeypatch.setattr(feed, "DELAY", 0)


@pytest.mark.parametrize(
    "bad",
    [
        "https://evil.example/s/Fake",
        "https://t.me.fake/s/Fake",
        "@A/../q",
        "@x",
        "https://t.me/+secret",
        "http://t.me/s/test",
        "https://t.me/s/Somebody?before=-1",
        "https://user@t.me/s/Cinema",
        "@not a channel",
        "https://t.me/s/Somebody?q=anything",
    ],
)
def test_invalid_source(bad):
    with pytest.raises(ValueError):
        feed.parse_channel(bad)


def test_parse_links_labels_access_codes_and_cursor():
    assert feed.parse_channel(f"https://t.me/s/{NAME}?before=31") == (NAME, 31)
    assert feed.parse_channel("@" + NAME) == (NAME, 0)
    html = message(4, "ignored", "AnotherChannel") + message(10, "too new")
    html += message(
        9,
        f'标题：旅行者<br>线路甲 <a href="{SHARE}">下载</a><br>'
        "线路乙 https://pan.quark.cn/s/QWEF89 密码：9Z9a<br>"
        '<a href="https://example.org/a">https://pan.quark.cn/s/notReal</a><br>'
        '<a href="https://pan.quark.cn.invalid/s/abcdef">伪链接</a><br>'
        "<script>https://pan.quark.cn/s/wrong</script><br>"
        "https://pan.quark.cn/s/another<br>其他密码：hH13",
    )
    html += f'<a class="tme_messages_more" href="/s/{NAME}?before=9"></a>'
    rows, older = feed.parse_page(html, NAME, 10)
    assert len(rows) == 1 and older == 9
    row = rows[0]
    assert row["title"] == "旅行者" and row["day"] == "2021-03-10"
    assert [(x["code"], x["pwd"]) for x in row["links"]] == [
        ("abcdef012345", "Ab12"),
        ("QWEF89", "9Z9a"),
        ("another", ""),
    ]
    assert not any(v in row["text"] for v in ("http", "hH13", "9Z9a", "Ab12"))
    assert (
        feed.parse_page(
            html.replace("/s/", "https://spoof/s/", 1).replace('href="/s/', 'href="//spoof/s/'), NAME, 10
        )[1]
        == 0
    )


def test_public_fetch_is_fixed_host_anonymous_and_bounded(monkeypatch):
    def handle(request):
        assert request.url.host == "t.me" and request.url.path == "/s/" + NAME
        assert request.url.params["before"] == "4" and "cookie" not in request.headers
        return httpx.Response(200, headers={"Content-Type": "text/html"}, text=message(1, "示例"))

    with httpx.Client(transport=httpx.MockTransport(handle), cookies={"cookie": COOKIE}) as client:
        assert feed.fetch(NAME, 4, client=client)[0][0]["id"] == 1
        monkeypatch.setattr(feed, "MAX_HTML", 20)
        with pytest.raises(ValueError, match="过大"):
            feed.fetch(NAME, 4, client=client)


def test_full_history_preview_transfer_and_reopen(pair, tmp_path, monkeypatch):
    c, provider = pair
    assert not c.post(ROOT + "search", json={}).is_success
    login(c, provider)
    calls = []

    def read(name, before=0, **kw):
        calls.append((name, before, kw.get("query", "")))
        return page([23, 24], name, True) if not before else page(range(1, 23), name)

    monkeypatch.setattr(feed, "fetch", read)
    before = len(provider.calls)
    assert c.post(ROOT + "candidates", json={"address": "@" + NAME}).is_success
    assert not calls and not c.post(ROOT + "search", json={}).json()["sources"]
    assert c.post(ROOT + "sync", json={"address": f"https://t.me/s/{NAME}?before=12"}).is_success
    channels = c.app.state.quark.channel
    done(channels.slots[0])
    assert calls == [(NAME, 0, ""), (NAME, 23, "")]
    assert len(provider.calls) == before
    assert c.post(ROOT + "search", json={"anchor": True}).json()["total"] == 11
    first = c.post(ROOT + "search", json={}).json()
    assert first["total"] == 24 and first["has_more"] and first["items"][0]["post"] == 24
    assert len(c.post(ROOT + "search", json={"page": 2}).json()["items"]) == 4
    q = {"query": "第 1 期 合成纪录"}
    listing = c.post(ROOT + "search", json=q)
    assert not any(s in listing.text for s in ("Ab12", "abcdef012345", COOKIE, "pwd="))
    ref = listing.json()["items"][0]["shares"][0]["ref"]
    assert len(calls) == 2
    other = feed.Channels(channels.store)
    assert other.resolve(ref) == (SHARE.split("?")[0], "Ab12")
    assert other.search(feed.Search())["total"] == 24
    assert not any(NAME in c.get(path).text for path in ("/api/diagnostics", "/api/cue/state"))
    for path in tmp_path.glob("cinebridge.db*"):
        raw = path.read_bytes()
        assert all(t.encode() not in raw for t in (NAME, "合成纪录", "abcdef012345", COOKIE))
    assert not c.post("/api/quark/share/preview", json={"link": SHARE, "channel_ref": ref}).is_success
    preview = c.post("/api/quark/share/preview", json={"channel_ref": ref})
    assert preview.is_success and not any(r.url.path.endswith("/save") for r in provider.calls)
    assert not c.post(ROOT + "search", json=q).json()["items"][0]["shares"][0]["imported"]
    confirm = {"id": preview.json()["id"], "folder": "dir1", "fids": ["vid1"]}
    assert c.post("/api/quark/share/save", json=confirm).json()["status"] == "pending"
    provider.pending = False
    assert c.post("/api/quark/share/status").json()["status"] == "completed"
    assert c.post(ROOT + "search", json=q).json()["items"][0]["shares"][0]["imported"]
    assert c.delete(ROOT + NAME).is_success
    assert not channels.search(feed.Search())["total"]
    with pytest.raises(ValueError):
        channels.resolve(ref)


def test_backfill_resumes_after_pause_and_closes_newer_gap(pair, monkeypatch):
    c, provider = pair
    login(c, provider)
    ch = c.app.state.quark.channel
    calls = []
    pending = threading.Event()
    release = threading.Event()

    def fetch(name, before=0, **kw):
        calls.append(before)
        if not before and len(calls) == 1:
            return page([4, 5], name, True)
        if len(calls) == 2:
            pending.set()
            release.wait(2)
            return page([3], name)
        if before == 0:
            return page([8, 9], name, True)
        if before == 8:
            return page([5, 6, 7], name, True)
        if before == 4:
            return page([1, 2, 3], name)
        raise AssertionError(before)

    monkeypatch.setattr(feed, "fetch", fetch)
    ch.start("@" + NAME)
    assert pending.wait(2)
    assert c.post(ROOT + NAME + "/pause").is_success
    release.set()
    clone = feed.Channels(ch.store)
    clone.start(automatic=True)
    slot = clone.slots[0]
    assert slot.status()["paused"] and slot.status()["count"] == 2 and not slot.running
    clone.start()
    done(slot)
    assert slot.status()["count"] == 9 and not slot.status()["more"]
    assert calls == [0, 4, 0, 8, 4]


def test_cross_channel_search_opt_in_and_privacy(pair, monkeypatch):
    c, p = pair
    login(c, p)
    ch = c.app.state.quark.channel
    online = []

    def read(name, before=0, query="", **kw):
        if query:
            online.append(query)
            return page([4], name)
        return page([6], name)

    monkeypatch.setattr(feed, "fetch", read)
    for i, name in enumerate([NAME, "Other_Test"]):
        ch.start("@" + name)
        done(ch.slots[i])
    assert ch.search(feed.Search(query="第4期"))["total"] == 0
    assert len(online) == 0
    for query in (SHARE, "cookie=Secret", "磁力 magnet:xyz", "密码 12"):
        with pytest.raises(ValueError):
            ch.search(feed.Search(query=query, online=True))
    result = ch.search(feed.Search(query="第4期", online=True, source=NAME))
    assert online == ["第4期"] and result["total"] == 1
    assert ch.resolve(result["items"][0]["shares"][0]["ref"])[1] == "Ab12"
    assert ch.search(feed.Search(query="第6期"))["total"] == 2
    assert ch.search(feed.Search(query="第6期", source="Other_Test"))["total"] == 1
    ch.suggest("@Temporary")
    c.app.state.quark.reset()
    assert ch.search(feed.Search())["candidates"] == []
    assert ch.search(feed.Search())["sources"] == []
