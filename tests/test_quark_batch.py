"""End-to-end missing-only transfers through an isolated fake drive."""

import threading
import time

import pytest
from test_quark import SHARE, login
from test_quark_cinema import episode, snapshot
from test_quark_fill import BASE, TITLE, file, folder, post
from test_quark_fill import flow as flow

from cinebridge import quark, quark_batch
from cinebridge.quark_episode import Gap, covered, episode_rank, gaps, share_match
from cinebridge.quark_titles import episode_of


def series_with_holes(wall, drive):
    rows = []
    drive.tree["series"] = []
    drive.share = {"0": [folder("bundle", TITLE + " 全十一季")], "bundle": []}
    for n, existing in [(1, [1, 2]), (6, [1, 3, 4]), (9, [1, 2, 3, 4, 7])]:
        season = f"S{n:02}"
        dest, src = "my" + season, "from" + season
        drive.tree["series"].append(folder(dest, season))
        drive.tree[dest] = []
        drive.share["bundle"].append(folder(src, season))
        drive.share[src] = []
        for ep in range(1, max(existing) + 1):
            tag = f"{season}E{ep:02}"
            name = f"{TITLE}.{tag}.1080p.mkv"
            drive.share[src].append(file(tag, name))
            if ep not in existing:
                continue
            drive.tree[dest].append(file("local" + tag, name))
            rows.append(episode("local" + tag, name, root_name="剧", source="shows", path=[TITLE, season]))
    drive.share["fromS06"].extend(
        [
            file("sub", TITLE + ".S06E02.1080p.chs.srt"),
            file("notSub", TITLE + ".S06E04.ass"),
            file("trailer", TITLE + ".S06E02.Trailer.mkv"),
            file("joined", TITLE + ".S06E02-03.mkv"),
            file("unknown", "未标注.mkv"),
            file("otherSeason", TITLE + ".S09E05.mkv"),
            file("doc", "说明.txt"),
            file("wrongSub", TITLE + ".S06E02.720p.srt"),
        ]
    )
    scan = snapshot(*rows)
    scan["sources"] = [{"name": "剧", "folder": "shows", "kind": "series"}]
    wall.publish(scan, {"auto": False, "online": False}, wall.cancel)
    return wall.wall()["items"][0]["id"]


def plan(flow, season=0):
    c, drive, lib, _ = flow
    uid = series_with_holes(lib.cinema, drive)
    assert lib.cinema.item(uid)["gaps"] == {"6": [2], "9": [5, 6]}
    repair = dict(uid=uid, season=season)
    preview = post(c, "share/preview", link=SHARE, repair=repair)
    result = post(c, "share/compare", id=preview["id"], **repair)
    assert not drive.saves
    return preview, result


def picks(result):
    return [dict(key=r["options"][0]["key"], subtitles=True) for r in result["entries"] if r["options"]]


def wait_for_job(c, lib, reply):
    lib.transfers.worker.join(15)
    assert not lib.transfers.worker.is_alive()
    return post(c, "share/status", job=reply["fill"]["id"])


@pytest.mark.parametrize("immediate", [True, False])
def test_only_holes_end_up_in_original_season_dirs(flow, immediate):
    c, drive, lib, _ = flow
    drive.immediate = immediate
    preview, result = plan(flow)
    assert [(r["season"], r["episode"]) for r in result["entries"]] == [(6, 2), (9, 5), (9, 6)]
    assert all(len(r["options"]) == 1 for r in result["entries"])
    assert all(not r["options"][0]["review"] for r in result["entries"])
    assert result["entries"][0]["options"][0]["subtitles"] == [TITLE + ".S06E02.1080p.chs.srt"]
    assert result["entries"][2]["path"] == f"剧 / {TITLE} / S09"
    assert not c.post(
        BASE + "share/save", json={"id": preview["id"], "folder": "myS06", "fids": ["bundle"]}
    ).is_success
    selections = picks(result)
    for bad in [[], [{"key": "1" * 32}], selections[:1] * 2, [{"key": selections[0]["key"], "folder": "0"}]]:
        assert not c.post(BASE + "share/batch", json={"id": result["id"], "picks": bad}).is_success
    assert not drive.saves
    reply = post(c, "share/batch", id=result["id"], picks=selections)
    assert not c.post(BASE + "share/batch", json={"id": result["id"], "picks": selections}).is_success
    last = wait_for_job(c, lib, reply)
    assert last["status"] == "completed"
    assert len(last["fill"]["batch"]["results"]) == 3
    assert last["fill"]["batch"]["results"][0]["path"] == f"剧 / {TITLE} / S06"
    status = c.get(BASE + "status").json()
    assert not status["pending"] and status["lastBatch"] == reply["fill"]["id"]
    assert TITLE not in str(status)
    assert post(c, "share/status", job=status["lastBatch"]) == last
    assert [(s["to_pdir_fid"], s["fid_list"]) for s in drive.saves] == [
        ("myS06", ["S06E02", "sub"]),
        ("myS09", ["S09E05"]),
        ("myS09", ["S09E06"]),
    ]
    assert not lib.cinema.item(result["uid"])["gaps"]
    assert "share-secret" not in str(lib.read()["fill"])
    assert lib.cinema.wall()["items"][0]["missing"] == 0


def test_existing_share_needs_no_special_link_and_user_can_deselect(flow):
    c, drive, lib, _ = flow
    uid = series_with_holes(lib.cinema, drive)
    drive.share["fromS09"].append(file("alternate", TITLE + ".S09E05.720p.mp4"))
    drive.tree["myS09"].append(file("already", "06.mp4"))
    page = post(c, "share/preview", link=SHARE)
    plan = post(c, "share/compare", id=page["id"], uid=uid)
    assert len(plan["entries"][1]["options"]) == 2
    assert not plan["entries"][2]["options"]
    options = plan["entries"][1]["options"]
    both = [{"key": o["key"]} for o in options]
    assert not c.post(BASE + "share/batch", json={"id": plan["id"], "picks": both}).is_success
    chosen = next(o for o in options if "720p" in o["name"])
    reply = post(c, "share/batch", id=plan["id"], picks=[{"key": chosen["key"]}])
    assert wait_for_job(c, lib, reply)["status"] == "completed"
    assert [s["fid_list"] for s in drive.saves] == [["alternate"]]
    assert lib.cinema.item(uid)["gaps"] == {"6": [2], "9": [6]}


def test_directory_move_and_new_episode_between_preview_and_confirmation(flow):
    c, drive, lib, _ = flow
    _, result = plan(flow)
    drive.tree["series"][1]["file_name"] = "已经改名"
    drive.tree["myS09"].append(file("another", "其他版本.S09E05.mkv"))
    reply = post(c, "share/batch", id=result["id"], picks=picks(result))
    final = wait_for_job(c, lib, reply)
    assert final["status"] == "partial"
    assert [r["state"] for r in final["fill"]["batch"]["results"]] == ["skipped", "skipped", "completed"]
    assert [s["fid_list"] for s in drive.saves] == [["S09E06"]]


def test_only_selected_season_and_explicit_approval_for_unlabeled_titles(flow):
    c, drive, lib, _ = flow
    uid = series_with_holes(lib.cinema, drive)
    drive.share["0"] = [folder("fromS06", "第六季")]
    drive.share["fromS06"] = [file("untitled", "02.mp4")]
    repair = dict(uid=uid, season=6)
    page = post(c, "share/preview", link=SHARE, repair=repair)
    assert not c.post(BASE + "share/compare", json={"id": page["id"], "uid": uid, "season": 9}).is_success
    result = post(c, "share/compare", id=page["id"], **repair)
    assert len(result["entries"]) == 1 and result["entries"][0]["options"][0]["review"]
    assert not c.post(BASE + "share/batch", json={"id": result["id"], "picks": picks(result)}).is_success
    chosen = picks(result)[0] | {"reviewed": True, "subtitles": False}
    reply = post(c, "share/batch", id=result["id"], picks=[chosen])
    assert wait_for_job(c, lib, reply)["status"] == "completed"
    assert drive.saves[0]["fid_list"] == ["untitled"]


@pytest.mark.parametrize("case", ["lost", "restart", "timeout", "rejected"])
def test_never_replay_uncertain_or_stale_batches(flow, monkeypatch, case):
    c, drive, lib, _ = flow
    _, result = plan(flow)

    def error(*args):
        drive.saves.append(True)
        if case == "rejected":
            raise quark.ProviderRejected("拒绝")
        raise ValueError(quark.UNCERTAIN)

    monkeypatch.setattr(quark.Quark, "save", error)
    with lib.lock:
        reply = post_while_locked(lib, result)
        if case in ("restart", "timeout"):
            session = lib.read()
            job = session["fill"]
            if case == "restart":
                job["state"] = "submitting"
                job["batch"]["queue"].pop(0)
            else:
                job["batch"]["expires"] = int(time.time()) - 1
            lib.write(session)
    last = wait_for_job(c, lib, reply)
    assert last["status"] == {"timeout": "expired", "rejected": "failed"}.get(case, "uncertain")
    assert len(drive.saves) == {"lost": 1, "rejected": 3}.get(case, 0)
    assert "queue" not in lib.read()["fill"]["batch"]
    assert not lib.transfers.resume()


def post_while_locked(lib, result):
    return quark_batch.start(lib, quark_batch.Confirm(id=result["id"], picks=picks(result)))


def test_verified_airdates_combined_files_and_mismatched_edits():
    assert covered("Show.S01E01-E02.mkv", 1, 1) == {1, 2}
    assert covered("Show.S01E01E02.mkv", 1, 1) == {1, 2}
    assert covered("第1-3集.mp4", 1, 1) == {1, 2, 3}
    assert covered("S01E01-720p.mkv", 1, 1) == {1}
    files = [{"season": 1, "episode": 1, "name": "S01E01-02.mkv"}, {"season": 1, "episode": 4}]
    assert gaps(files) == {"1": [3]}
    meta = {"entries": {"1": {"aired": [1, 2, 3, 4, 5]}, "2": {"aired": []}}}
    assert gaps(files, meta) == {"1": [3, 5]}
    assert gaps([*files, {"season": 2, "episode": 1}], meta) == {"1": [3]}


@pytest.mark.parametrize(
    "name,expected",
    [
        ("第1-3集.mp4", {1, 2, 3}),
        ("第一、三集.mp4", {1, 3}),
        ("01-02.mp4", {1, 2}),
        ("01+03.mp4", {1, 3}),
        ("S06E01-E03.mkv", {1, 2, 3}),
        ("S06E01E02E03.mkv", {1, 2, 3}),
        ("S06E01+03.mkv", {1, 3}),
        ("S06E01+E03.mkv", {1, 3}),
        ("S06E01-720p.mkv", {1}),
        ("S06E01-10bit.mkv", {1}),
        ("S06E01-5.1.mkv", {1}),
        ("S06E01-2019.mkv", {1}),
    ],
)
def test_combined_file_covers_all_named_episodes_but_cannot_be_imported_as_one(name, expected):
    path = ["S06"]
    sn, ep, _ = episode_of(name, path)
    assert sn == 6 and covered(name, sn, ep) == expected
    gap = Gap(uid="a" * 32, season=sn, episode=ep)
    row = {"kind": "video", "name": name}
    single = len(expected) == 1
    assert (share_match(row, path, gap) == "exact") == single
    assert bool(quark_batch._target(row, path, {(sn, ep): gap})) == single


def test_season_sets_are_not_interpreted_as_the_final_season():
    gap = Gap(uid="a" * 32, season=6, episode=2)
    assert episode_rank("海上来信 11季合集", gap)[0] == 4
    assert episode_rank("海上来信 第十一季合集", gap)[0] == -1
    assert episode_rank("海上来信 S08-S11", gap)[0] == -1
    assert share_match({"name": "02.mkv", "kind": "video"}, ["11季合集"], gap) == "number"


def test_old_plan_cannot_be_submitted_after_reconnecting(flow):
    c, drive, lib, _ = flow
    _, result = plan(flow)
    assert c.delete(BASE.rstrip("/")).is_success
    drive.authorized = False
    login(c, drive)
    # Simulate the next scan rebuilding the same path and title under a new sign-in.
    lib.cinema.cancel = threading.Event()
    assert series_with_holes(lib.cinema, drive) == result["uid"]
    assert not c.post(BASE + "share/batch", json={"id": result["id"], "picks": picks(result)}).is_success
    assert not drive.saves


def test_large_shares_are_explicit_about_partial_previews_and_bound_hidden_choices(flow, monkeypatch):
    c, drive, lib, _ = flow
    uid = series_with_holes(lib.cinema, drive)
    drive.share["fromS06"].extend(
        file(f"alt{i}", f"{TITLE}.S06E02.{i}.mkv") for i in range(quark_batch.MAX_FILES * 3)
    )
    page = post(c, "share/preview", link=SHARE)
    monkeypatch.setattr(quark_batch, "MAX_PAGES", 3)
    result = post(c, "share/compare", id=page["id"], uid=uid)
    assert result["limited"] and result["pages"] == 3
    displayed = {o["key"] for entry in result["entries"] for o in entry["options"]}
    assert len(displayed) == quark_batch.MAX_FILES
    assert displayed == set(lib.resolve(result["id"], "repair")["choices"])
    assert not drive.saves


def test_existing_edition_under_season_blocks_preview_and_stale_confirmation(flow):
    c, drive, lib, _ = flow
    uid = series_with_holes(lib.cinema, drive)
    drive.tree["myS09"].append(folder("edition", "4K"))
    drive.tree["edition"] = [file("late", "05.mkv")]
    page = post(c, "share/preview", link=SHARE)
    result = post(c, "share/compare", id=page["id"], uid=uid, season=9)
    assert not result["entries"][0]["options"]
    assert result["entries"][1]["options"]
    assert not drive.saves
    drive.tree["edition"].append(file("second", "S09E06.2160p.mkv"))
    reply = post(c, "share/batch", id=result["id"], picks=picks(result))
    last = wait_for_job(c, lib, reply)
    assert last["fill"]["batch"]["results"][0]["state"] == "skipped"
    assert not drive.saves


@pytest.mark.parametrize(
    "name,result",
    [
        ("Postcards.UK.S06E02.mkv", None),
        ("Postcards [UK] S06E02.mkv", None),
        ("Postcards 英版 S06E02.mkv", None),
        ("Postcards.US.2011.S06E02.mkv", "exact"),
        ("Postcards.2016.S06E02.mkv", "exact"),
        ("Postcards.2004.S06E02.mkv", "review"),
        ("Postcards 美版 S06E02.mkv", "exact"),
    ],
)
def test_remakes_require_compatible_edition_and_year(name, result):
    show = dict(
        title=TITLE,
        original="Postcards",
        localTitle=TITLE,
        seasonRegion="US",
        year=2011,
        seasonInfo={"6": {"year": 2016}},
    )
    assert quark_batch._confidence(show, [], {"name": name}, 6) == result
    british = {**show, "seasonRegion": "GB", "original": "Both of Us"}
    assert quark_batch._edition_matches(british, "Both.of.Us.UK.S01E01")
    assert not quark_batch._edition_matches(british, "Both.of.Us.US.S01E01")


def test_numeric_season_folder_requires_review_and_never_assumes_a_season_from_bare_episode(flow):
    c, drive, lib, _ = flow
    uid = series_with_holes(lib.cinema, drive)
    drive.share["bundle"] = [folder("six", "06"), file("ambiguous", "02.mkv")]
    drive.share["six"] = [file("two", "02.mp4")]
    page = post(c, "share/preview", link=SHARE)
    result = post(c, "share/compare", id=page["id"], uid=uid, season=6)
    options = result["entries"][0]["options"]
    assert [(o["name"], o["review"]) for o in options] == [("02.mp4", True)]
    assert not c.post(BASE + "share/batch", json={"id": result["id"], "picks": picks(result)}).is_success
    assert not drive.saves


def test_official_numbering_skips_unreleased_episodes_inside_a_nonconsecutive_run():
    present = [{"season": 1, "episode": 1}, {"season": 1, "episode": 4}]
    assert gaps(present) == {"1": [2, 3]}
    assert gaps(present, {"entries": {"1": {"aired": [1, 2, 4]}}}) == {"1": [2]}


def test_single_episode_preview_checks_editions_even_if_episode_numbers_are_identical(flow):
    c, drive, lib, gap = flow
    lib.cinema.items[gap["uid"]]["seasonInfo"] = {"region": "US", "entries": {}}
    drive.share["0"] = [
        file("british", TITLE + ".UK.S01E01.mkv"),
        file("american", TITLE + ".US.S01E01.mkv"),
        file("unknown", "S01E01.mkv"),
        file("teaser", TITLE + ".S01E01.Trailer.mkv"),
    ]
    page = post(c, "share/preview", link=SHARE, gap=gap)
    assert [r["match"] for r in page["items"]] == ["blocked", "exact", "unknown", "blocked"]
    dest = post(c, "library/destination", **gap)
    body = dict(id=page["id"], folder="myS1", season_ticket=dest["ticket"])
    for invalid in (dict(fids=["british"], reviewed=True), dict(fids=["unknown"]), dict(fids=["teaser"])):
        assert not c.post(BASE + "share/save", json=body | invalid).is_success
    assert not drive.saves
