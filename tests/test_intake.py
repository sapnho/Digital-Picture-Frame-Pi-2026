"""The part of mail and upload that both share: where a file may go, what it
may be called, how it is written, and when it is a picture the frame has."""

from __future__ import annotations

import os

import pytest

from picframe3 import intake
from picframe3.config import Config
from picframe3.library.db import Library


@pytest.fixture
def config(tmp_path):
    cfg = Config()
    (tmp_path / "Pictures").mkdir()
    cfg.library.picture_folders = [str(tmp_path / "Pictures")]
    cfg.library.database = str(tmp_path / "state" / "library.db3")
    return cfg


def base(config) -> str:
    return os.path.realpath(config.library.picture_folders[0])


# -- where --------------------------------------------------------------------

def test_the_folder_is_inside_the_first_picture_folder(config):
    assert intake.resolve_folder(config, "Upload", "uploaded pictures", "Upload") == \
        os.path.join(base(config), "Upload")
    assert intake.resolve_folder(config, "", "uploaded pictures", "Upload") == base(config)
    assert intake.resolve_folder(config, "a/b", "x", "Upload") == os.path.join(base(config), "a", "b")


@pytest.mark.parametrize("wanted", ["../..", "../x", "a/../../b", ".ssh", "a/.hidden"])
def test_a_folder_that_climbs_or_hides_is_refused(config, wanted):
    with pytest.raises(intake.IntakeError) as caught:
        intake.resolve_folder(config, wanted, "uploaded pictures", "Upload")
    assert "uploaded pictures" in str(caught.value) and "Upload" in str(caught.value)


def test_a_link_out_of_the_picture_folder_is_refused(config, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    os.symlink(outside, os.path.join(base(config), "Upload"))
    with pytest.raises(intake.IntakeError):
        intake.resolve_folder(config, "Upload", "uploaded pictures", "Upload")


def test_there_must_be_a_picture_folder(config):
    config.library.picture_folders = []
    with pytest.raises(intake.IntakeError):
        intake.resolve_folder(config, "Upload", "x", "Upload")


def test_a_dropped_folder_becomes_a_subfolder(tmp_path):
    root = str(tmp_path)
    assert intake.subfolder(root, "") == root
    assert intake.subfolder(root, "Italy 2024") == os.path.join(root, "Italy 2024")
    assert intake.subfolder(root, "Italy 2024/Day 1") == os.path.join(root, "Italy 2024", "Day 1")


def test_a_dropped_path_cannot_climb_out(tmp_path):
    root = str(tmp_path)
    assert intake.subfolder(root, "../../etc") == os.path.join(root, "etc")
    assert intake.subfolder(root, "/abs/olute") == os.path.join(root, "abs", "olute")
    assert intake.subfolder(root, "a\\..\\b") == os.path.join(root, "a", "b")
    # A leading dot is stripped, as for a file name, so nothing is hidden from the scanner.
    assert intake.subfolder(root, ".hidden/ok") == os.path.join(root, "hidden", "ok")


def test_a_dropped_folder_is_followed_four_levels_deep(tmp_path):
    root = str(tmp_path)
    assert intake.subfolder(root, "a/b/c/d/e/f") == os.path.join(root, "a", "b", "c", "d")


# -- names --------------------------------------------------------------------

@pytest.mark.parametrize("given, expected", [
    ("beach.JPG", "beach.jpg"),
    ("C:\\Users\\anna\\beach.jpg", "beach.jpg"),
    ("../../etc/passwd.jpg", "passwd.jpg"),
    (".hidden.jpg", "hidden.jpg"),
    ("a<b>c|d?.jpg", "abcd.jpg"),
    ("tab\there.jpg", "tabhere.jpg"),
    ("   ", ""),
    ("..", ""),
])
def test_names_are_made_safe(given, expected):
    assert intake.clean_name(given) == expected


def test_a_very_long_name_is_cut_but_keeps_its_ending():
    name = intake.clean_name("x" * 400 + ".jpg")
    assert name.endswith(".jpg") and len(name) == 104


def test_a_taken_name_gets_a_number(tmp_path):
    folder = str(tmp_path)
    first = intake.write(folder, "a.jpg", b"1")
    second = intake.write(folder, "a.jpg", b"2")
    third = intake.write(folder, "a.jpg", b"3")
    assert [os.path.basename(p) for p in (first, second, third)] == \
        ["a.jpg", "a-1.jpg", "a-2.jpg"]


def test_a_file_is_written_whole_and_leaves_nothing_behind(tmp_path):
    path = intake.write(str(tmp_path / "new" / "folder"), "a.jpg", b"bytes")
    assert open(path, "rb").read() == b"bytes"
    assert oct(os.stat(path).st_mode & 0o777) == "0o644"
    assert os.listdir(os.path.dirname(path)) == ["a.jpg"]


def test_a_failed_write_leaves_no_partial_file(tmp_path, monkeypatch):
    def boom(*_a, **_k):
        raise OSError("disk full")
    monkeypatch.setattr(intake.os, "replace", boom)
    with pytest.raises(OSError):
        intake.write(str(tmp_path), "a.jpg", b"bytes")
    assert os.listdir(tmp_path) == []


# -- the same picture once ----------------------------------------------------

def put_in_library(config, name, data):
    folder = config.library.picture_folders[0]
    path = os.path.join(folder, name)
    with open(path, "wb") as fh:
        fh.write(data)
    library = Library(config.library.database)
    library.connect().execute(
        "INSERT INTO files(path, folder, basename, ext, mtime, size, indexed_at) "
        "VALUES (?, ?, ?, ?, 0, ?, 0)",
        (path, folder, name, os.path.splitext(name)[1], len(data)))
    library.close()
    return path


def test_a_picture_in_the_library_is_found_by_its_bytes(config):
    data = b"the same picture" * 50
    path = put_in_library(config, "phone.jpg", data)
    assert intake.in_library(config, len(data), intake.digest_of(data)) == path


def test_the_same_size_with_other_bytes_is_not_the_same_picture(config):
    data = b"a" * 500
    put_in_library(config, "phone.jpg", data)
    other = b"b" * 500
    assert intake.in_library(config, len(other), intake.digest_of(other)) is None


def test_a_file_that_is_gone_from_disk_does_not_count(config):
    data = b"c" * 300
    path = put_in_library(config, "gone.jpg", data)
    os.unlink(path)
    assert intake.in_library(config, len(data), intake.digest_of(data)) is None


def test_no_index_yet_means_not_known(config):
    assert intake.in_library(config, 10, "0" * 64) is None


def test_an_unreadable_index_means_not_known(config):
    os.makedirs(os.path.dirname(config.library.database), exist_ok=True)
    with open(config.library.database, "wb") as fh:
        fh.write(b"this is not a database")
    assert intake.in_library(config, 10, "0" * 64) is None
