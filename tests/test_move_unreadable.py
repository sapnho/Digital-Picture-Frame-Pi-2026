"""`picframe3 scan --move-unreadable` (issue #23, second half).

Once the scan said why files could not be read, Daniel asked for a way to get
the broken ones out without finding each by hand.  They are moved, never
deleted: into the deleted folder, with a journal line, so that the Removed tab
can put one back or delete them for good.  And only files that are really
broken -- a good photograph the frame merely cannot open yet must stay.
"""

import errno
import json
import os
import time

import pytest
from PIL import Image

from picframe3 import cli
from picframe3.library import cleanup
from picframe3.library.db import Library
from picframe3.library.removed import JOURNAL_NAME, RemovalLog
from picframe3.media import metadata

#: The first bytes of Daniel's two files.
DANIEL_1 = bytes.fromhex("8100810081008100") * 64
DANIEL_2 = bytes.fromhex("0400000000000000") * 64

LONG_AGO = time.time() - 3600


def _write(path, data: bytes, *, old: bool = True) -> str:
    with open(path, "wb") as fh:
        fh.write(data)
    if old:
        os.utime(path, (LONG_AGO, LONG_AGO))
    return str(path)


# -- what counts as broken ---------------------------------------------------

@pytest.mark.parametrize("data", [
    DANIEL_1,
    DANIEL_2,
    b"\x00" * 4096,
    b"",
    b"\xff\xd8\xff\xe0" + b"\x01" * 100,
])
def test_broken_files_are_recognised(tmp_path, data):
    assert metadata.damaged_reason(_write(tmp_path / "x.jpg", data))


@pytest.mark.parametrize("data", [
    b"\x00\x00\x00\x18ftypheic" + b"\x00" * 40,
    b"\x00\x00\x00\x18ftypavif" + b"\x00" * 40,
    b"\x00\x00\x00\x18ftypisom" + b"\x00" * 40,
    b"\xff\x0a" + b"\x00" * 40,
    b"<!DOCTYPE html><html>",
    b"%PDF-1.7\n",
    b"PK\x03\x04" + b"\x00" * 40,
    b"II*\x00" + b"\x00" * 40,
    b"8BPS" + b"\x00" * 40,
])
def test_good_files_of_another_kind_are_not_broken(tmp_path, data):
    assert metadata.damaged_reason(_write(tmp_path / "x.jpg", data)) is None


def test_a_picture_that_opens_is_not_broken(tmp_path):
    path = tmp_path / "ok.jpg"
    Image.new("RGB", (40, 30), "red").save(path)
    assert metadata.damaged_reason(str(path)) is None


def test_videos_are_never_called_broken(tmp_path):
    assert metadata.damaged_reason(_write(tmp_path / "clip.mp4", DANIEL_1)) is None


@pytest.mark.parametrize("exc", [
    PermissionError(errno.EACCES, "denied"),
    OSError(errno.EIO, "I/O error"),
    FileNotFoundError(errno.ENOENT, "gone"),
    Image.DecompressionBombError("too big"),
])
def test_trouble_that_is_not_the_files_fault_is_not_broken(tmp_path, monkeypatch, exc):
    path = _write(tmp_path / "x.jpg", DANIEL_1)

    def refuse(*_a, **_k):
        raise exc
    monkeypatch.setattr(metadata.Image, "open", refuse)
    assert metadata.damaged_reason(path) is None


def test_a_format_pillow_knows_but_cannot_open_is_broken(tmp_path, monkeypatch):
    path = _write(tmp_path / "x.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 40)

    def fail(*_a, **_k):
        raise SyntaxError("broken PNG file")
    monkeypatch.setattr(metadata.Image, "open", fail)
    assert "damaged" in metadata.damaged_reason(path)


def test_a_file_still_arriving_is_left_alone(tmp_path):
    fresh = _write(tmp_path / "fresh.jpg", DANIEL_1, old=False)
    old = _write(tmp_path / "old.jpg", DANIEL_1)
    found = cleanup.find_damaged([fresh, old])
    assert [p for p, _ in found.damaged] == [old]
    assert found.too_new == [fresh]


# -- moving ------------------------------------------------------------------

@pytest.fixture
def lib(tmp_path):
    db = Library(str(tmp_path / "lib.db3"))
    yield db
    db.close()


def test_broken_files_move_into_the_deleted_folder_with_a_journal_line(tmp_path, lib):
    root = tmp_path / "pics"
    root.mkdir()
    broken = _write(root / "4A9A9761.jpg", DANIEL_1)
    heic = _write(root / "phone.jpg", b"\x00\x00\x00\x18ftypheic" + b"\x00" * 40)
    deleted = tmp_path / "deleted"

    done = cleanup.move_damaged([broken, heic], lib, str(deleted))

    assert list(done.moved) == [broken]
    assert not os.path.exists(broken)
    assert (deleted / "4A9A9761.jpg").read_bytes() == DANIEL_1
    assert os.path.exists(heic)                      # a good photo stays
    [entry] = RemovalLog(str(deleted)).in_trash()
    assert entry["original_path"] == broken
    assert entry["source"] == "scan"
    assert "81 00 81 00" in entry["reason"]
    assert entry["digest"]


def test_a_taken_name_in_the_deleted_folder_is_not_overwritten(tmp_path, lib):
    deleted = tmp_path / "deleted"
    deleted.mkdir()
    (deleted / "x.jpg").write_bytes(b"already here")
    broken = _write(tmp_path / "x.jpg", DANIEL_2)
    done = cleanup.move_damaged([broken], lib, str(deleted))
    assert done.moved[broken].endswith("x-1.jpg")
    assert (deleted / "x.jpg").read_bytes() == b"already here"


def test_a_file_that_was_once_a_picture_keeps_what_the_index_knew(tmp_path, lib):
    """Broken since it was indexed: the row's metadata goes into the journal
    and the row itself goes, exactly as with a removal on the web page."""
    path = tmp_path / "was_fine.jpg"
    Image.new("RGB", (40, 30), "blue").save(path)
    meta = metadata.read(str(path))
    meta.title = "Lake"
    st = os.stat(path)
    lib.upsert(meta, mtime=st.st_mtime, size=st.st_size)
    _write(path, DANIEL_1)

    cleanup.move_damaged([str(path)], lib, str(tmp_path / "deleted"))

    [entry] = RemovalLog(str(tmp_path / "deleted")).in_trash()
    assert entry["title"] == "Lake"
    assert lib.by_path(str(path)) is None


def test_a_file_that_cannot_be_moved_is_reported_not_raised(tmp_path, lib, monkeypatch):
    broken = _write(tmp_path / "x.jpg", DANIEL_1)

    def refuse(*_a, **_k):
        raise PermissionError(errno.EACCES, "Permission denied")
    monkeypatch.setattr(cleanup.shutil, "move", refuse)
    done = cleanup.move_damaged([broken], lib, str(tmp_path / "deleted"))
    assert done.failed == {broken: "Permission denied"}
    assert os.path.exists(broken)
    assert not os.path.exists(tmp_path / "deleted" / JOURNAL_NAME)


# -- the command -------------------------------------------------------------

def _config(tmp_path, root) -> str:
    path = tmp_path / "picframe3.yaml"
    path.write_text(
        "library:\n"
        f"  database: {tmp_path / 'lib.db3'}\n"
        f"  picture_folders: [{root}]\n"
        f"  deleted_folder: {tmp_path / 'deleted'}\n")
    return str(path)


@pytest.fixture
def daniels_folder(tmp_path):
    root = tmp_path / "pics"
    root.mkdir()
    Image.new("RGB", (40, 30), "red").save(root / "ok.jpg")
    _write(root / "4A9A9761.jpg", DANIEL_1)
    _write(root / "DSCI0045.JPG", DANIEL_2)
    _write(root / "doc.jpg", b"%PDF-1.4")
    return root


def test_without_the_option_the_scan_only_says_what_it_could_do(
        tmp_path, daniels_folder, capsys):
    assert cli.main(["-c", _config(tmp_path, daniels_folder), "scan"]) == 0
    out = capsys.readouterr().out
    assert "2 of them are damaged beyond use" in out
    assert "--move-unreadable" in out
    assert (daniels_folder / "4A9A9761.jpg").exists()
    assert not (tmp_path / "deleted").exists()


def test_with_the_option_the_broken_ones_move_and_the_rest_stay(
        tmp_path, daniels_folder, capsys):
    config = _config(tmp_path, daniels_folder)
    assert cli.main(["-c", config, "scan", "--move-unreadable"]) == 0
    out = capsys.readouterr().out
    assert "moved 2 damaged files" in out
    assert "Removed tab" in out
    assert "left 1 file(s) where they are" in out
    assert not (daniels_folder / "4A9A9761.jpg").exists()
    assert not (daniels_folder / "DSCI0045.JPG").exists()
    assert (daniels_folder / "doc.jpg").exists()
    assert (daniels_folder / "ok.jpg").exists()
    lines = (tmp_path / "deleted" / JOURNAL_NAME).read_text().splitlines()
    assert sorted(json.loads(x)["stored_as"] for x in lines) == [
        "4A9A9761.jpg", "DSCI0045.JPG"]

    # A second run finds nothing left to move.
    assert cli.main(["-c", config, "scan", "--move-unreadable"]) == 0
    out = capsys.readouterr().out
    assert "damaged files to" not in out
    assert "none of them is damaged beyond use" in out


def test_the_web_page_learns_why_and_can_put_it_back(tmp_path, daniels_folder):
    """The moved file is an ordinary row on the Removed tab: it carries the
    reason, and "Put it back" returns it to the folder it came from."""
    pytest.importorskip("fastapi")
    import asyncio

    from fastapi.testclient import TestClient

    from picframe3.app import PicFrame
    from picframe3.config import Config
    from picframe3.control.http import HttpServer
    from picframe3.library.playlist import Playlist
    from picframe3.library.scanner import Scanner

    cli.main(["-c", _config(tmp_path, daniels_folder), "scan", "--move-unreadable"])

    config = Config()
    config.library.picture_folders = [str(daniels_folder)]
    config.library.database = str(tmp_path / "lib.db3")
    config.library.deleted_folder = str(tmp_path / "deleted")
    app = PicFrame(config)
    app.library = Library(config.library.database)
    app.removals = RemovalLog(config.library.deleted_folder)
    app.scanner = Scanner(app.library, [str(daniels_folder)])
    app.playlist = Playlist(app.library)
    try:
        client = TestClient(HttpServer(app, config.http).api)
        rows = {r["stored_as"]: r for r in client.get("/api/removed").json()}
        assert rows["4A9A9761.jpg"]["source"] == "scan"
        assert "81 00 81 00" in rows["4A9A9761.jpg"]["reason"]
        result = asyncio.run(app._restore_removed("4A9A9761.jpg"))
        assert result.get("ok", True) is not False
        assert (daniels_folder / "4A9A9761.jpg").read_bytes() == DANIEL_1
    finally:
        app.library.close()


def test_the_removed_tab_shows_the_reason_and_names_the_scan():
    from importlib.resources import files
    js = (files("picframe3") / "web" / "app.js").read_text(encoding="utf-8")
    assert 'scan: "picframe3 scan"' in js
    assert "Could not be read: ${escapeHtml(r.reason)}" in js
