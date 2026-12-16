"""Identical files, found and settled (issue #31).

The check looks for files that are exactly the same bytes -- not for pictures
that look alike -- and removes the extra copies the way every removal goes: into
the deleted folder, with a journal line, so the Removed tab can put one back.
What these tests pin down is the part that is easy to get wrong: removing a
duplicate must never take the copy that stays off the wall, which is what a
normal removal does on purpose.
"""

import os
import shutil
import time

import pytest

from picframe3.library.digest import file_digest
from picframe3.library.duplicates import DuplicateFinder, suggest_keep
from picframe3.library.playlist import Playlist
from picframe3.library.scanner import Scanner


def _copy(photo_dir, src, dst):
    target = photo_dir / dst
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(photo_dir / src, target)
    return str(target)


def _find(library):
    finder = DuplicateFinder(library)
    finder.run()
    return finder, finder.status()


def _playlist_paths(library):
    playlist = Playlist(library, persist=False)
    return [r.path for r in (library.get(i) for i in playlist._ids) if r is not None]


# -- finding ----------------------------------------------------------------

def test_nothing_is_found_where_nothing_was_copied(library):
    _, status = _find(library)
    assert status["state"] == "done"
    assert status["group_count"] == 0
    assert status["groups"] == []


def test_a_copy_under_another_name_is_found(library, photo_dir):
    copy = _copy(photo_dir, "2024/exif.jpg", "2023/holiday.jpg")
    library_scan = Scanner(library, [str(photo_dir)])
    library_scan.scan()

    _, status = _find(library)

    assert status["group_count"] == 1
    assert status["extra_files"] == 1
    group = status["groups"][0]
    assert sorted(f["path"] for f in group) == sorted(
        [str(photo_dir / "2024" / "exif.jpg"), copy])
    assert status["wasted_bytes"] == os.path.getsize(copy)


def test_same_size_but_different_bytes_is_not_a_duplicate(library, photo_dir):
    """The size is only the way in.  Two files that weigh the same are two
    files until the bytes say otherwise."""
    original = photo_dir / "2024" / "exif.jpg"
    other = photo_dir / "2023" / "lookalike.jpg"
    data = bytearray(original.read_bytes())
    data[-3] ^= 0xFF                      # same length, one byte different
    other.write_bytes(bytes(data))
    Scanner(library, [str(photo_dir)]).scan()

    _, status = _find(library)

    assert status["group_count"] == 0


def test_only_files_that_share_a_size_are_read(library, photo_dir, monkeypatch):
    """Without the size test in front, this reads the whole library."""
    _copy(photo_dir, "2024/exif.jpg", "2023/holiday.jpg")
    Scanner(library, [str(photo_dir)]).scan()
    read = []
    real = file_digest
    monkeypatch.setattr("picframe3.library.duplicates.file_digest",
                        lambda p: read.append(p) or real(p))

    _find(library)

    # Flat-colour test pictures can weigh the same by accident, and then they
    # are read too -- that is the rule, not a leak.  Everything else is not.
    records = library.query("SELECT * FROM files")
    sizes = [r.size for r in records]
    expected = {r.path for r in records if sizes.count(r.size) > 1}
    assert {str(photo_dir / "2024" / "exif.jpg"),
            str(photo_dir / "2023" / "holiday.jpg")} <= expected
    assert set(read) == expected
    assert len(read) < len(records)


def test_a_digest_is_remembered_until_the_file_changes(library, photo_dir, monkeypatch):
    copy = _copy(photo_dir, "2024/exif.jpg", "2023/holiday.jpg")
    Scanner(library, [str(photo_dir)]).scan()
    finder = DuplicateFinder(library)
    finder.run()
    read = []
    real = file_digest
    monkeypatch.setattr("picframe3.library.duplicates.file_digest",
                        lambda p: read.append(p) or real(p))

    finder.run()                          # nothing changed: nothing is read
    assert read == []

    os.utime(copy, (time.time() + 60, time.time() + 60))
    finder.run()                          # one file was touched: only it is read
    assert read == [copy]


def test_the_biggest_saving_comes_first(library, photo_dir):
    _copy(photo_dir, "2024/exif.jpg", "2023/a.jpg")
    _copy(photo_dir, "2023/img00.jpg", "2024/b.jpg")
    _copy(photo_dir, "2023/img00.jpg", "2024/c.jpg")
    Scanner(library, [str(photo_dir)]).scan()

    _, status = _find(library)

    wasted = [g[0]["size"] * (len(g) - 1) for g in status["groups"]]
    assert len(wasted) == 2
    assert wasted == sorted(wasted, reverse=True)


def test_a_file_that_has_gone_is_not_a_duplicate(library, photo_dir):
    copy = _copy(photo_dir, "2024/exif.jpg", "2023/holiday.jpg")
    Scanner(library, [str(photo_dir)]).scan()
    os.remove(copy)                       # gone from the disk, still in the index

    _, status = _find(library)

    assert status["group_count"] == 0
    assert status["unreadable"] == 1


# -- which copy stays -------------------------------------------------------

def test_a_name_that_looks_like_a_copy_is_not_the_one_kept(library, photo_dir):
    _copy(photo_dir, "2024/exif.jpg", "2023/exif (1).jpg")
    _copy(photo_dir, "2024/exif.jpg", "2023/exif copy.jpg")
    Scanner(library, [str(photo_dir)]).scan()

    _, status = _find(library)

    group = status["groups"][0]
    assert group[0]["basename"] == "exif.jpg"
    assert [f["keep"] for f in group] == [True, False, False]


def test_the_oldest_copy_is_kept_when_the_names_do_not_say(library, photo_dir):
    a = _copy(photo_dir, "2024/exif.jpg", "2023/a.jpg")
    b = _copy(photo_dir, "2024/exif.jpg", "2023/b.jpg")
    os.utime(a, (2_000_000_000, 2_000_000_000))
    os.utime(b, (1_000_000_000, 1_000_000_000))
    Scanner(library, [str(photo_dir)]).scan()
    records = [library.by_path(a), library.by_path(b)]

    assert suggest_keep(records).path == b


# -- removing: the frame ----------------------------------------------------

@pytest.fixture
def frame(tmp_path, photo_dir):
    """A PicFrame with a library and no screen."""
    from picframe3.app import PicFrame
    from picframe3.config import Config
    from picframe3.library.db import Library
    from picframe3.library.removed import RemovalLog

    config = Config()
    config.library.picture_folders = [str(photo_dir)]
    config.library.database = str(tmp_path / "library.db3")
    config.library.deleted_folder = str(tmp_path / "deleted")
    app = PicFrame(config)
    app.library = Library(config.library.database)
    app.removals = RemovalLog(config.library.deleted_folder)
    app.scanner = Scanner(app.library, [str(photo_dir)])
    app.scanner.scan()
    app.playlist = Playlist(app.library, persist=False)
    app.advanced = 0

    async def advance(*args, **kwargs):
        app.advanced += 1

    app._advance = advance
    yield app
    app.library.close()


@pytest.fixture
def twin(frame, photo_dir):
    """exif.jpg and a copy of it, both indexed."""
    original = str(photo_dir / "2024" / "exif.jpg")
    copy = _copy(photo_dir, "2024/exif.jpg", "2023/exif (1).jpg")
    frame.scanner.scan()
    frame.playlist.refresh()
    return frame.library.by_path(original), frame.library.by_path(copy)


@pytest.mark.asyncio
async def test_the_extra_copy_goes_to_the_trash_and_the_other_stays(frame, twin):
    keep, extra = twin

    result = await frame._remove_duplicates(
        [{"keep": keep.id, "remove": [extra.id]}], source="http")

    assert result["ok"] and result["removed"] == 1
    assert result["freed"] == extra.size
    assert os.path.exists(keep.path)
    assert not os.path.exists(extra.path)
    assert frame.library.by_path(extra.path) is None
    assert frame.library.by_path(keep.path) is not None
    entry = frame.removals.latest()
    assert entry["source"] == "duplicates"
    assert entry["duplicate_of"] == keep.path
    assert entry["original_path"] == extra.path
    assert os.path.exists(os.path.join(frame.removals.folder, entry["stored_as"]))


@pytest.mark.asyncio
async def test_the_copy_that_stays_is_not_held_out(frame, twin):
    """The trap.  A normal removal holds the picture's content out of the
    playlist, copies included; here that would take the one that was meant to
    stay off the wall."""
    keep, extra = twin

    await frame._remove_duplicates([{"keep": keep.id, "remove": [extra.id]}],
                                   source="http")
    frame.scanner.scan()                  # and a later scan does not hold it either
    frame.playlist.refresh()

    assert not frame.library.by_path(keep.path).held
    assert keep.path in _playlist_paths(frame.library)
    assert frame.library.hold_summary()["held"] == 0


@pytest.mark.asyncio
async def test_a_removed_duplicate_can_be_put_back(frame, twin):
    keep, extra = twin
    await frame._remove_duplicates([{"keep": keep.id, "remove": [extra.id]}],
                                   source="http")

    result = await frame._restore_removed(frame.removals.latest()["stored_as"])

    assert result["ok"]
    assert os.path.exists(extra.path)
    assert frame.library.by_path(extra.path) is not None


@pytest.mark.asyncio
async def test_a_file_that_changed_since_the_check_is_left_alone(frame, twin):
    keep, extra = twin
    with open(extra.path, "ab") as fh:    # no longer the same bytes
        fh.write(b"edited")

    result = await frame._remove_duplicates(
        [{"keep": keep.id, "remove": [extra.id]}], source="http")

    assert result["removed"] == 0
    assert result["skipped"] == [{"id": extra.id, "why": "no longer the same file"}]
    assert os.path.exists(extra.path)


@pytest.mark.asyncio
async def test_nothing_is_removed_when_the_copy_to_keep_is_gone(frame, twin):
    keep, extra = twin
    os.remove(keep.path)

    result = await frame._remove_duplicates(
        [{"keep": keep.id, "remove": [extra.id]}], source="http")

    assert result["removed"] == 0
    assert os.path.exists(extra.path)


@pytest.mark.asyncio
async def test_the_copy_to_keep_is_never_removed_even_if_listed(frame, twin):
    keep, extra = twin

    result = await frame._remove_duplicates(
        [{"keep": keep.id, "remove": [keep.id, extra.id]}], source="http")

    assert result["removed"] == 1
    assert os.path.exists(keep.path)
    assert {"id": keep.id, "why": "that is the copy to keep"} in result["skipped"]


@pytest.mark.asyncio
async def test_a_different_picture_is_not_removed_as_a_duplicate(frame, photo_dir):
    keep = frame.library.by_path(str(photo_dir / "2024" / "exif.jpg"))
    other = frame.library.by_path(str(photo_dir / "2023" / "img00.jpg"))

    result = await frame._remove_duplicates(
        [{"keep": keep.id, "remove": [other.id]}], source="http")

    assert result["removed"] == 0
    assert os.path.exists(other.path)


@pytest.mark.asyncio
async def test_the_network_can_be_forbidden_from_removing(frame, twin):
    keep, extra = twin
    frame.config.http.allow_delete = False

    result = await frame._remove_duplicates(
        [{"keep": keep.id, "remove": [extra.id]}], source="http")

    assert not result["ok"]
    assert os.path.exists(extra.path)


@pytest.mark.asyncio
async def test_removing_the_picture_on_the_wall_moves_the_show_on(frame, twin):
    keep, extra = twin
    frame.current = [extra]

    await frame._remove_duplicates([{"keep": keep.id, "remove": [extra.id]}],
                                   source="http")

    assert frame.advanced == 1


@pytest.mark.asyncio
async def test_a_picture_that_is_not_on_the_wall_does_not_interrupt_it(frame, twin):
    keep, extra = twin
    frame.current = [keep]

    await frame._remove_duplicates([{"keep": keep.id, "remove": [extra.id]}],
                                   source="http")

    assert frame.advanced == 0


@pytest.mark.asyncio
async def test_all_settles_every_group_with_its_suggestion(frame, photo_dir):
    _copy(photo_dir, "2024/exif.jpg", "2023/exif copy.jpg")
    _copy(photo_dir, "2023/img00.jpg", "2024/img00 (1).jpg")
    _copy(photo_dir, "2023/img00.jpg", "2024/img00 (2).jpg")
    frame.scanner.scan()
    finder = frame.duplicate_finder()
    finder.run()
    assert finder.status()["group_count"] == 2

    result = await frame._remove_duplicates(None, source="http")

    assert result["removed"] == 3
    assert os.path.exists(photo_dir / "2024" / "exif.jpg")
    assert os.path.exists(photo_dir / "2023" / "img00.jpg")
    assert finder.status()["group_count"] == 0
    frame.scanner.scan()
    finder.run()
    assert finder.status()["group_count"] == 0


@pytest.mark.asyncio
async def test_a_group_with_one_left_is_settled(frame, photo_dir):
    _copy(photo_dir, "2024/exif.jpg", "2023/a.jpg")
    _copy(photo_dir, "2024/exif.jpg", "2023/b.jpg")
    frame.scanner.scan()
    finder = frame.duplicate_finder()
    finder.run()
    group = finder.status()["groups"][0]
    assert len(group) == 3

    await frame._remove_duplicates(
        [{"keep": group[0]["id"], "remove": [group[1]["id"]]}], source="http")

    left = finder.status()["groups"]
    assert len(left) == 1 and len(left[0]) == 2
    assert left[0][0]["keep"] and not left[0][1]["keep"]


# -- the web page -----------------------------------------------------------

@pytest.fixture
def client(frame):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from picframe3.control.http import HttpServer

    return TestClient(HttpServer(frame, frame.config.http).api)


def _wait_done(client):
    for _ in range(100):
        status = client.get("/api/duplicates").json()
        if status["state"] != "running":
            return status
        time.sleep(0.05)
    raise AssertionError("the check did not finish")


def test_the_page_can_start_a_check_and_read_what_it_found(client, twin):
    keep, extra = twin

    started = client.post("/api/duplicates/scan").json()
    status = _wait_done(client)

    assert started["started"] is True
    assert status["state"] == "done"
    assert status["group_count"] == 1
    assert [f["path"] for f in status["groups"][0]] == [keep.path, extra.path]


def test_the_page_can_settle_one_group(client, twin):
    keep, extra = twin
    client.post("/api/duplicates/scan")
    _wait_done(client)

    reply = client.post("/api/duplicates/remove", json={
        "groups": [{"keep": keep.id, "remove": [extra.id]}]})

    assert reply.status_code == 200
    assert reply.json()["removed"] == 1
    assert not os.path.exists(extra.path)
    row = client.get("/api/removed").json()[0]
    assert row["duplicate_of"] == keep.path
    assert row["source"] == "duplicates"


def test_the_page_can_settle_everything(client, twin):
    keep, extra = twin
    client.post("/api/duplicates/scan")
    _wait_done(client)

    reply = client.post("/api/duplicates/remove", json={"all": True})

    assert reply.json()["removed"] == 1
    assert os.path.exists(keep.path) and not os.path.exists(extra.path)


def test_the_page_must_say_what_to_remove(client):
    assert client.post("/api/duplicates/remove", json={}).status_code == 422


def test_removal_over_the_network_can_be_switched_off(client, frame, twin):
    keep, extra = twin
    frame.config.http.allow_delete = False

    reply = client.post("/api/duplicates/remove", json={"all": True})

    assert reply.status_code == 403
    assert os.path.exists(extra.path)
