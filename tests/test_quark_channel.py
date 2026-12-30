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


def test_finds_all_providers_and_selects_the_right_share_in_a_digest(pair, monkeypatch):
    client, drive = pair
    login(client, drive)
    # Fictional shares and public text only. The first post has no Quark URL.
    html = message(5, '奧本海默 (2023) <a href="https://www.alipan.com/s/example">网盘</a>')
    html += message(
        6,
        '电影👇<br>另一部电影<br><a href="https://pan.quark.cn/s/other123">夸克</a><br>'
        '奥 本 海 默<br>4K 双语<br><a href="https://pan.baidu.com/s/sample">百度</a><br>'
        f'<a href="{SHARE}">夸克</a><br>第三部电影<br>https://pan.quark.cn/s/third123',
    )
    html += message(9, "另一部电影<br>《奥本海默》主演的新片")
    monkeypatch.setattr(feed, "fetch", lambda name, *args, **kwargs: feed.parse_page(html, name))
    channels = client.app.state.quark.channel
    channels.start("@" + NAME)
    done(channels.slots[0])
    body = {"query": "奥本海默"}
    result = client.post(ROOT + "search", json=body).json()
    assert result["total"] == 3 and result["quark_total"] == 1
    digest, ali, other = result["items"]
    assert digest["post"] == 6 and digest["providers"] == ["百度网盘"]
    assert ali["post"] == 5 and ali["providers"] == ["阿里云盘"] and not ali["shares"]
    assert other["post"] == 9
    assert len(digest["shares"]) == 3
    found = digest["shares"][0]
    assert found["matched"] and "4K" in found["label"]
    assert channels.resolve(found["ref"])[1] == "Ab12"
    assert "pan.quark.cn" not in str(result) and "Ab12" not in str(result)
    strict = client.post(ROOT + "search", json=body | {"only": True}).json()
    assert strict["total"] == 1 and strict["hidden"] == 2
    older = client.post(ROOT + "search", json=body | {"source": NAME.lower(), "before": 6}).json()
    assert [v["post"] for v in older["items"]] == [5]


def test_direct_permalink_is_exact_anonymous_and_does_not_subscribe(pair, monkeypatch):
    c, p = pair
    path = ROOT + "post"
    body = {"name": NAME, "post": 83}
    assert not c.post(path, json=body).is_success
    login(c, p)
    calls = []

    def read(name, before=0, **kw):
        calls.append((name, before))
        return page([82, 83], name)

    monkeypatch.setattr(feed, "fetch", read)
    for bad in [
        dict(name="evil.site"),
        dict(name="private/path"),
        dict(post=-1),
        dict(post=0),
        dict(post=1.02),
    ]:
        assert not c.post(path, json=body | bad).is_success
    assert calls == []
    row = c.post(path, json=body).json()
    assert calls == [(NAME, 84)] and row["post"] == 83
    assert "https://" not in str(row)
    assert not c.post(ROOT + "search", json={}).json()["sources"]
    channels = c.app.state.quark.channel
    ref = row["shares"][0]["ref"]
    assert channels.resolve(ref)[1] == "Ab12"
    assert not c.post(path, json=body | {"post": 84}).is_success
    c.app.state.quark.reset()
    with pytest.raises(ValueError):
        channels.resolve(ref)


def test_existing_post_reparsed_on_online_refresh_without_query_logging(pair, monkeypatch):
    c, drive = pair
    login(c, drive)
    channels = c.app.state.quark.channel

    def read(name, before=0, query="", **kwargs):
        label = "新版描述" if query else "旧版描述"
        return feed.parse_page(message(7, f"示例剧 {label}<br>{SHARE}", name), name)

    monkeypatch.setattr(feed, "fetch", read)
    channels.start("@" + NAME)
    done(channels.slots[0])
    query = feed.Search(query="示例剧")
    first = channels.search(query)["items"][0]
    ref = first["shares"][0]["ref"]
    assert "旧版" in first["title"]
    online = channels.search(feed.Search(query="示例剧", online=True))["items"][0]
    assert online["shares"][0]["ref"] == ref and "新版" in online["title"]
    again = feed.Channels(c.app.state.store)
    assert "新版" in again.search(query)["items"][0]["title"]
    assert not again.slots[0].remote
    original_fetches = len(drive.calls)
    assert again.public_post(NAME.lower(), 7)["post"] == 7
    assert len(drive.calls) == original_fetches


def test_preview_feedback_is_temporary_and_ref_specific(pair, monkeypatch):
    c, p = pair
    login(c, p)
    channels = c.app.state.quark.channel
    monkeypatch.setattr(feed, "fetch", lambda name, *args, **kw: page([1, 2], name))
    channels.start("@" + NAME)
    done(channels.slots[0])
    query = feed.Search(query="合成纪录短片")
    rows = channels.search(query)["items"]
    first, second = (i["shares"][0]["ref"] for i in rows)
    assert rows[0]["post"] == 2
    channels.note_preview(first, False)
    channels.note_preview(second, True)
    rows = channels.search(query)["items"]
    assert [i["post"] for i in rows] == [1, 2]
    assert [i["shares"][0]["preview"] for i in rows] == [True, False]
    channels.clear()
    assert not channels._previews()


def test_regular_search_never_automatically_sends_keywords_out(pair, monkeypatch):
    c, p = pair
    login(c, p)
    channels = c.app.state.quark.channel
    entries = message(9, "恶G之家 第一季<br>" + SHARE)
    entries += message(10, "恶搞之家 第三季")
    entries += message(11, "另一部喜剧 6季全<br>描述：这是《恶搞之家》主演的新剧。<br>" + SHARE)
    entries += message(12, "恶搞之家 特别集<br>" + SHARE)
    entries += message(13, "《另一部》新剧，恶搞之家导演参与。")
    entries += message(14, "Family Guy S01E01<br>" + SHARE)
    monkeypatch.setattr(feed, "fetch", lambda name, *args, **kw: feed.parse_page(entries, name))
    channels.start("@" + NAME)
    done(channels.slots[0])
    monkeypatch.setattr(feed, "fetch", lambda *args, **kw: pytest.fail("unexpected remote keyword"))
    assert channels.search(feed.Search(query="恶搞之家"))["total"] == 5
    gap = feed.Gap(uid="a" * 32, season=1, episode=1)
    query = feed.Search(query="恶搞之家", gap=gap)
    short = channels.search(query, aliases=["Family Guy"])
    assert short["related"] == 3 and short["other_episodes"] == 1
    assert [row["post"] for row in short["items"]] == [14, 9]
    query.related = True
    broad = channels.search(query)
    assert len(broad["items"]) == 4 and broad["items"][0]["post"] == 9
    assert {r["hint"] for r in broad["items"][1:]} == {"仅正文提及", "特别篇"}
    for hidden in ("t.me/Example_Channel/9", "telegram.me/Test", "https://example.org/?password=abc"):
        with pytest.raises(ValueError):
            channels.search(feed.Search(query=hidden, online=True))


def test_online_older_history_is_searchable_offline_and_preserves_cursor(pair, monkeypatch):
    c, p = pair
    login(c, p)
    ch = c.app.state.quark.channel
    calls = []

    def fetch(name, before=0, query="", **kw):
        calls.append(query)
        if query:
            return page([3, 13], name)
        return page([10], name)

    monkeypatch.setattr(feed, "fetch", fetch)
    ch.start("@" + NAME)
    done(ch.slots[0])
    slot = ch.slots[0]
    state = {k: slot.data.get(k) for k in ("cursor", "gap", "cutoff")}
    assert ch.search(feed.Search(query="第3期", online=True))["total"] == 1
    assert ch.search(feed.Search(query="第3期"))["total"] == 1
    assert [row["post"] for row in ch.search(feed.Search())["items"]] == [10, 3]
    assert {k: slot.data.get(k) for k in state} == state
    assert "第3期" not in str(slot.data)
    again = feed.Channels(c.app.state.store)
    assert again.search(feed.Search(query="第3期"))["total"] == 1
    assert calls == ["", "第3期"]


def test_digest_matches_correct_season_even_if_a_different_season_comes_first(pair, monkeypatch):
    c, drive = pair
    login(c, drive)
    ch = c.app.state.quark.channel
    html = message(
        15,
        "美剧更新<br>云海日记 第五季<br>https://pan.quark.cn/s/wrong123<br>"
        "云海日记 第二季<br>https://pan.quark.cn/s/right123<br>"
        "云海日记 S02E01<br>https://pan.quark.cn/s/exact123",
    )
    monkeypatch.setattr(feed, "fetch", lambda name, before=0, **kw: feed.parse_page(html, name, before))
    ch.start("@" + NAME)
    done(ch.slots[0])
    info = ch.search(feed.Search(query="云海日记", gap=feed.Gap(uid="1" * 32, season=2, episode=1)))
    assert info["total"] == 1 and info["items"][0]["hint"] == "季集号匹配"
    shares = info["items"][0]["shares"]
    assert [s["matched"] for s in shares] == [True, True, False]
    assert "exact123" in ch.resolve(shares[0]["ref"])[0]


def test_compact_pages_legacy_upgrade_lazy_open_and_idle_reload(pair, monkeypatch):
    client, drive = pair
    login(client, drive)
    ch = client.app.state.quark.channel
    monkeypatch.setattr(feed, "fetch", lambda name, *a, **kw: page([1, 2, 70, 259], name))
    ch.start("@" + NAME)
    done(ch.slots[0])
    expected = ch.search(feed.Search(query="合成纪录"))
    original = expected["items"][0]["shares"][0]["ref"]
    ch.stop()
    store = ch.store
    # Simulate an existing database created before the derived search column.
    with store.write_db() as db:
        db.execute("ALTER TABLE quark_feed DROP COLUMN projection")
        raw = db.execute("SELECT value FROM settings WHERE key=?", (feed.KEY,)).fetchone()[0]
        header = feed.json.loads(store.cipher.decrypt(raw.encode()))
        del header["count"]
        db.execute(
            "UPDATE settings SET value=? WHERE key=?",
            (store.cipher.encrypt(feed.json.dumps(header).encode()).decode(), feed.KEY),
        )
    upgraded = feed.Channels(store)
    assert upgraded.search(feed.Search(query="合成纪录")) == expected
    upgraded.stop()
    with store.db() as db:
        projections = [r[0] for r in db.execute("SELECT projection FROM quark_feed")]
        assert len(projections) == 3
        assert all(x and b"abcdef012345" not in x and original.encode() not in x for x in projections)

    restored = feed.Channels(store)
    slot = restored.slots[0]
    assert slot.status()["count"] == 4
    assert not slot.posts and not slot.loaded
    assert restored.search(feed.Search(query="合成纪录")) == expected
    assert len(slot.posts) == 4
    with restored.lock:
        restored._timer.cancel()
        restored._deadline = 0
        restored._expire()
    assert restored._timer is None and not slot.posts
    assert slot.status()["count"] == 4 and not slot.loaded
    assert restored.public_post(NAME, 259)["shares"][0]["ref"] == original
    assert restored.resolve(original)[1] == "Ab12"
    restored.stop()


def test_projection_repair_and_channel_forget(pair, monkeypatch):
    client, drive = pair
    login(client, drive)
    ch = client.app.state.quark.channel
    monkeypatch.setattr(feed, "fetch", lambda name, *a, **kw: page([1, 2, 129], name))
    ch.start("@" + NAME)
    done(ch.slots[0])
    expected = ch.search(feed.Search(query="合成纪录"))
    ch.stop()
    with ch.store.write_db() as db:
        db.execute("UPDATE quark_feed SET projection=? WHERE block=0", (b"damaged",))
        db.execute("UPDATE quark_feed SET projection=NULL WHERE block=2")
    assert ch.search(feed.Search(query="合成纪录")) == expected
    with ch.store.db() as db:
        assert all(len(row[0]) > 50 for row in db.execute("SELECT projection FROM quark_feed"))
    ch.clear(NAME)
    assert not ch.slots[0].posts and not ch.slots[0].pages.unpack.cache_info().currsize
    with ch.store.db() as db:
        assert db.execute("SELECT count(*) FROM quark_feed").fetchone()[0] == 0
    ch.stop()


def test_inflight_synced_page_keeps_snapshot_when_idle(pair, monkeypatch):
    client, drive = pair
    login(client, drive)
    ch = client.app.state.quark.channel
    monkeypatch.setattr(feed, "fetch", lambda name, *a, **kw: page([2, 5], name))
    ch.start("@" + NAME)
    done(ch.slots[0])
    slot = ch.slots[0]
    rows, _ = slot.rows()
    slot.running = True
    assert not slot.release() and len(slot.posts) == 2
    slot.running = False
    assert slot.release() and not slot.posts
    assert rows[0].full()["id"] == rows[0].number
    assert ch.search(feed.Search(query="第 5 期"))["total"] == 1
    ch.stop()
