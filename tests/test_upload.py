"""Pictures dropped onto the web page (issue #30).

The request is a plain ``PUT`` with the file as its body, so these go through
the real application with a test client: the size guard, the login, the
settings and the folder on disk are all in the path.
"""

from __future__ import annotations

import io
import os

import pytest
from PIL import Image

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from picframe3 import upload  # noqa: E402
from picframe3.app import PicFrame  # noqa: E402
from picframe3.config import Config  # noqa: E402
from picframe3.control.http import HttpServer  # noqa: E402
from picframe3.events import Action  # noqa: E402
from picframe3.library.db import Library  # noqa: E402


def jpeg(colour=(200, 120, 40), size=(800, 600)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, colour).save(buf, "JPEG")
    return buf.getvalue()


@pytest.fixture
def config(tmp_path):
    cfg = Config()
    (tmp_path / "Pictures").mkdir()
    cfg.library.picture_folders = [str(tmp_path / "Pictures")]
    cfg.library.database = str(tmp_path / "state" / "library.db3")
    cfg.upload.enabled = True
    return cfg


@pytest.fixture
def frame(config):
    return PicFrame(config)


@pytest.fixture
def client(frame, config):
    return TestClient(HttpServer(frame, config.http).api)


def base(config) -> str:
    return os.path.realpath(config.library.picture_folders[0])


def tree(config) -> list[str]:
    found = []
    for root, _dirs, files in os.walk(base(config)):
        for name in files:
            found.append(os.path.relpath(os.path.join(root, name), base(config)))
    return sorted(found)


def put(client, name, data, folder=None, **headers):
    params = {"name": name}
    if folder is not None:
        params["folder"] = folder
    return client.put("/api/upload", params=params, content=data, headers=headers)


# -- off until switched on ------------------------------------------------------

def test_uploads_are_off_by_default():
    assert Config().upload.enabled is False


def test_a_frame_with_uploads_off_refuses_and_says_how_to_switch_them_on(client, config):
    config.upload.enabled = False
    reply = put(client, "a.jpg", jpeg())
    assert reply.status_code == 403
    assert "switched off" in reply.json()["detail"]
    assert tree(config) == []


def test_the_page_can_ask_what_it_may_do(client, config):
    info = client.get("/api/upload").json()
    assert info["enabled"] is True
    assert info["folder"] == "Upload" and info["max_file_mb"] == 500
    assert ".jpg" in info["extensions"] and ".mp4" in info["extensions"]
    config.upload.enabled = False
    config.library.include_videos = False
    info = client.get("/api/upload").json()
    assert info["enabled"] is False and ".mp4" not in info["extensions"]


def test_the_status_names_a_folder_setting_that_does_not_work(client, config):
    config.upload.save_to = "../../etc"
    assert "cannot be used" in client.get("/api/upload").json()["error"]


# -- a picture arrives -----------------------------------------------------------

def test_a_picture_is_saved_in_the_upload_folder(client, config):
    data = jpeg()
    reply = put(client, "beach.JPG", data)
    assert reply.status_code == 200
    assert reply.json() == {"status": "saved", "name": "beach.jpg",
                            "size": len(data), "folder": "Upload"}
    path = os.path.join(base(config), "Upload", "beach.jpg")
    assert open(path, "rb").read() == data
    assert tree(config) == ["Upload/beach.jpg"]          # no .part file left


def test_the_name_is_kept_and_not_dated(client, config):
    put(client, "IMG_0001.jpg", jpeg())
    assert tree(config) == ["Upload/IMG_0001.jpg"]


def test_a_dropped_folder_keeps_its_name_as_a_subfolder(client, config):
    reply = put(client, "a.jpg", jpeg(), folder="Italy 2024/Day 1")
    assert reply.json()["folder"] == "Upload/Italy 2024/Day 1"
    assert tree(config) == ["Upload/Italy 2024/Day 1/a.jpg"]


def test_two_folders_with_the_same_file_names_do_not_meet(client, config):
    put(client, "IMG_0001.jpg", jpeg((1, 2, 3)), folder="Rome")
    put(client, "IMG_0001.jpg", jpeg((9, 8, 7)), folder="Florence")
    assert tree(config) == ["Upload/Florence/IMG_0001.jpg", "Upload/Rome/IMG_0001.jpg"]


def test_a_folder_name_cannot_climb_out(client, config, tmp_path):
    reply = put(client, "a.jpg", jpeg(), folder="../../../elsewhere")
    assert reply.status_code == 200
    assert tree(config) == ["Upload/elsewhere/a.jpg"]
    assert not (tmp_path / "elsewhere").exists()


def test_a_file_name_with_folders_in_it_is_cut_to_its_name(client, config):
    put(client, "../../x/evil.jpg", jpeg())
    assert tree(config) == ["Upload/evil.jpg"]


def test_a_taken_name_with_other_content_gets_a_number(client, config):
    put(client, "a.jpg", jpeg((10, 10, 10)))
    reply = put(client, "a.jpg", jpeg((200, 200, 200)))
    assert reply.json()["name"] == "a-1.jpg"
    assert tree(config) == ["Upload/a-1.jpg", "Upload/a.jpg"]


def test_the_same_picture_twice_is_saved_once(client, config):
    data = jpeg((33, 66, 99))
    put(client, "a.jpg", data)
    again = put(client, "other-name.jpg", data)
    assert again.status_code == 200
    assert again.json()["status"] == "duplicate"
    assert tree(config) == ["Upload/a.jpg"]


def test_a_picture_that_was_removed_by_hand_may_be_uploaded_again(client, config):
    data = jpeg((5, 5, 5))
    put(client, "a.jpg", data)
    os.unlink(os.path.join(base(config), "Upload", "a.jpg"))
    assert put(client, "a.jpg", data).json()["status"] == "saved"


def test_a_picture_the_frame_has_from_elsewhere_is_not_saved_again(client, config):
    data = jpeg((7, 77, 177))
    folder = base(config)
    existing = os.path.join(folder, "from-the-phone.jpg")
    with open(existing, "wb") as fh:
        fh.write(data)
    library = Library(config.library.database)
    library.connect().execute(
        "INSERT INTO files(path, folder, basename, ext, mtime, size, indexed_at) "
        "VALUES (?, ?, ?, ?, 0, ?, 0)",
        (existing, folder, "from-the-phone.jpg", ".jpg", len(data)))
    library.close()
    reply = put(client, "same.jpg", data)
    assert reply.json() == {"status": "duplicate", "name": "same.jpg",
                            "size": len(data), "same_as": "from-the-phone.jpg"}
    assert tree(config) == ["from-the-phone.jpg"]


# -- what is refused ---------------------------------------------------------------

def test_a_web_page_called_a_jpg_is_refused_with_the_reason(client, config):
    reply = put(client, "a.jpg", b"<html><body>not a picture</body></html>" * 20)
    assert reply.status_code == 415
    assert "a.jpg cannot be used" in reply.json()["detail"]
    assert tree(config) == [] and os.listdir(os.path.join(base(config), "Upload")) == []


def test_a_file_that_is_neither_picture_nor_video_is_refused(client, config):
    reply = put(client, "notes.txt", b"hello")
    assert reply.status_code == 415
    assert tree(config) == []


def test_a_name_that_is_nothing_after_cleaning_is_refused(client):
    assert put(client, "...", jpeg()).status_code == 415


def test_a_video_needs_videos_switched_on(client, config):
    clip = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64
    assert put(client, "clip.mp4", clip).status_code == 200
    config.library.include_videos = False
    reply = put(client, "clip2.mp4", clip + b"\x01")
    assert reply.status_code == 415 and "videos are switched off" in reply.json()["detail"]


def test_a_heic_is_kept_without_looking(client, config):
    reply = put(client, "IMG_1.HEIC", b"\x00\x00\x00\x18ftypheic" + b"\x00" * 64)
    assert reply.status_code == 200
    assert tree(config) == ["Upload/IMG_1.heic"]


def test_an_empty_file_is_refused(client):
    assert put(client, "a.jpg", b"").status_code == 400


def test_a_file_larger_than_the_setting_is_refused_before_it_is_read(client, config):
    config.upload.max_file_mb = 2
    reply = put(client, "big.jpg", b"\xff\xd8" + b"0" * (3 * 1024 * 1024))
    assert reply.status_code == 413
    assert tree(config) == []


def test_the_limit_follows_the_setting_and_only_for_this_path(client, config):
    config.upload.max_file_mb = 10
    body = jpeg(size=(2400, 1800))
    assert len(body) < 10 * 1024 * 1024
    assert put(client, "ok.jpg", body).status_code == 200
    # Every other path keeps the one-megabyte limit.
    reply = client.post("/api/command", content=b"x" * (2 * 1024 * 1024),
                        headers={"content-type": "application/json"})
    assert reply.status_code == 413


def test_a_disk_that_would_be_left_too_full_refuses(client, config, monkeypatch):
    monkeypatch.setattr(upload, "_free_space", lambda folder: 10 * 1024 * 1024)
    reply = put(client, "a.jpg", jpeg())
    assert reply.status_code == 507
    assert tree(config) == []


def test_a_folder_setting_that_leaves_the_picture_folder_refuses(client, config):
    config.upload.save_to = "../../etc"
    reply = put(client, "a.jpg", jpeg())
    assert reply.status_code == 409 and "cannot be used" in reply.json()["detail"]


# -- who may ---------------------------------------------------------------------------

def test_a_page_on_another_site_cannot_upload(client, config):
    reply = put(client, "a.jpg", jpeg(), origin="https://evil.example")
    assert reply.status_code == 403
    assert tree(config) == []


def test_with_a_password_set_an_upload_needs_it(config):
    config.http.auth_user = "wolfgang"
    config.http.auth_password = "secret"
    frame = PicFrame(config)
    client = TestClient(HttpServer(frame, config.http).api)
    assert put(client, "a.jpg", jpeg()).status_code == 401
    assert tree(config) == []
    reply = client.put("/api/upload", params={"name": "a.jpg"}, content=jpeg(),
                       auth=("wolfgang", "secret"))
    assert reply.status_code == 200


# -- the frame notices ----------------------------------------------------------------

def test_without_the_watcher_the_frame_rescans_after_an_upload(client, frame, config):
    sent = []
    frame.bus.submit = lambda command: sent.append(command) or True
    config.library.watch = False
    put(client, "a.jpg", jpeg())
    assert [c.action for c in sent] == [Action.RESCAN]
    sent.clear()
    config.library.watch = True
    put(client, "b.jpg", jpeg((1, 1, 1)))
    assert sent == []


def test_a_refused_upload_does_not_wake_the_scanner(client, frame, config):
    sent = []
    frame.bus.submit = lambda command: sent.append(command) or True
    config.library.watch = False
    put(client, "a.txt", b"hello")
    assert sent == []


def test_the_state_carries_the_frames_hostname_for_the_page_header(monkeypatch):
    import socket

    from picframe3.app import PicFrame
    from picframe3.config import Config

    monkeypatch.setattr(socket, "gethostname", lambda: "frame-wohnzimmer.local")
    frame = PicFrame(Config())
    assert frame.state().as_dict()["display"]["hostname"] == "frame-wohnzimmer"
