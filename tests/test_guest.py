"""The page where guests add a photograph and see it on the frame (issue #38)."""

from __future__ import annotations

import asyncio
import io
import os

import pytest
from PIL import Image

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from picframe3 import intake, phone, uischema, upload  # noqa: E402
from picframe3.app import PicFrame  # noqa: E402
from picframe3.config import Config  # noqa: E402
from picframe3.control.http import HttpServer  # noqa: E402
from picframe3.control.mcp import LOCKED_SECTIONS  # noqa: E402
from picframe3.events import Action, Command  # noqa: E402
from picframe3.library.db import Library  # noqa: E402
from picframe3.library.scanner import Scanner  # noqa: E402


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
    cfg.guest.enabled = True
    return cfg


@pytest.fixture
def frame(config):
    frame = PicFrame(config)
    frame.library = Library(config.library.database)
    frame.scanner = Scanner(frame.library, config.library.picture_folders)
    frame.sent = []
    frame.bus.submit = frame.sent.append
    yield frame
    frame.scanner.close()
    frame.library.close()


@pytest.fixture
def client(frame, config):
    return TestClient(HttpServer(frame, config.http).api)


def add(client, name="beach.jpg", data=None):
    return client.put("/add/photo", params={"name": name}, content=data or jpeg())


# -- who gets in ---------------------------------------------------------------

def test_it_is_off_until_switched_on(config, frame, client):
    assert Config().guest.enabled is False
    config.guest.enabled = False
    page = client.get("/add")
    assert page.status_code == 404 and "switched off" in page.text
    assert client.get("/add/status").status_code == 404
    assert add(client).status_code == 404
    assert client.post("/add/control/pause").status_code == 404
    assert client.post("/add/show/x").status_code == 404
    assert frame.sent == []
    assert os.listdir(config.library.picture_folders[0]) == []


def test_the_page_and_what_it_loads(client):
    assert "Add your photo" in client.get("/add").text
    for path in ("/add/guest.js", "/add/guest.css", "/style.css", "/favicon.ico"):
        assert client.get(path).status_code == 200, path


@pytest.mark.parametrize("typed", ["/add/", "/Add", "/Add/", "/ADD", "/ADD/"])
def test_the_address_as_people_type_it(client, config, typed):
    """It answered {"detail":"Not Found"} with a slash at the end (issue #38)."""
    assert "Add your photo" in client.get(typed).text
    config.guest.enabled = False
    page = client.get(typed)
    assert page.status_code == 404 and "switched off" in page.text


def test_guests_need_no_password_and_get_nothing_else(config, frame):
    config.http.auth_user, config.http.auth_password = "owner", "secret"
    api = HttpServer(frame, config.http).api
    client = TestClient(api)
    assert client.get("/add").status_code == 200
    assert client.get("/add/status").status_code == 200
    ticket = add(client).json()["ticket"]
    assert client.post(f"/add/show/{ticket}").status_code == 200
    assert client.post("/add/control/pause").status_code == 200
    frame.sent.clear()
    paths = HttpServer(frame, config.http).api.openapi()["paths"]
    assert len(paths) > 40
    for path, methods in paths.items():
        # /api/health is open for monitoring; /save has its own list and its
        # own tests in test_phone.py.
        if path.startswith(("/add", "/save/")) or path == "/api/health":
            continue
        for method in methods:
            url = path.replace("{file_id}", "1").replace("{stored_as}", "x").replace(
                "{action}", "next")
            assert client.request(method.upper(), url).status_code == 401, (method, url)
    assert client.get("/api/guest/card").status_code == 401
    assert frame.sent == []


def test_the_list_of_what_a_guest_can_reach(client):
    """A new address without a login is a decision, not an accident."""
    paths = client.app.openapi()["paths"]
    assert {p for p in paths if p.startswith("/add")} == {
        "/add/status", "/add/photo", "/add/show/{ticket}", "/add/control/{button}"}


def test_other_websites_are_refused_here_too(client):
    evil = {"Origin": "https://evil.example"}
    assert client.post("/add/control/next", headers=evil).status_code == 403
    assert client.put("/add/photo", params={"name": "a.jpg"}, content=jpeg(),
                      headers=evil).status_code == 403
    assert client.get("/add", headers={"Host": "evil.example"}).status_code == 403


def test_an_assistant_cannot_switch_it_on():
    assert "guest" in LOCKED_SECTIONS


# -- adding --------------------------------------------------------------------

def test_a_photo_is_added_without_the_owners_upload_switch(client, config):
    assert config.upload.enabled is False
    reply = add(client)
    assert reply.status_code == 200
    assert reply.json()["status"] == "saved"
    assert set(reply.json()) == {"status", "name", "ticket"}      # no paths
    assert os.path.exists(os.path.join(
        config.library.picture_folders[0], "Upload", "beach.jpg"))
    # The owner's own page stays as closed as it was.
    assert client.put("/api/upload", params={"name": "b.jpg"},
                      content=jpeg((1, 2, 3))).status_code == 403


def test_the_size_limit_is_the_upload_setting(client, config):
    config.upload.max_file_mb = 1
    assert add(client, data=b"x" * (1024 * 1024 + 1)).status_code == 413
    config.upload.max_file_mb = 3
    # Past the one megabyte everything else is held to; refused as no picture.
    assert add(client, data=b"x" * (2 * 1024 * 1024)).status_code == 415


def test_a_file_that_is_no_picture_is_refused(client):
    reply = add(client, "a.jpg", b"<html>")
    assert reply.status_code == 415
    assert reply.json()["detail"] == "The frame cannot show this file."
    assert add(client, "a.txt", b"hello").status_code == 415


def test_a_photo_that_stops_arriving_gives_its_place_back(frame, monkeypatch):
    monkeypatch.setattr(upload, "STALL_SECONDS", 0.05)

    class Request:
        headers = {"content-length": "1000"}

        async def stream(self):
            yield b"x" * 10
            await asyncio.sleep(30)

    with pytest.raises(upload.UploadError) as refused:
        asyncio.run(upload.take(frame, Request(), "a.jpg", guest=True))
    assert refused.value.status == 408
    folder = os.path.join(frame.config.library.picture_folders[0], "Upload")
    assert os.listdir(folder) == []


# -- showing it ----------------------------------------------------------------

def test_a_new_photo_goes_up_without_waiting_for_the_watcher(client, frame):
    ticket = add(client).json()["ticket"]
    assert frame.library.count() == 0
    assert client.post(f"/add/show/{ticket}").status_code == 200
    (command,) = frame.sent
    assert command.action is Action.JUMP and command.source == "guest"
    assert frame.library.get(command.payload["id"]).basename == "beach.jpg"
    # Again, and it is the same picture, indexed once.
    assert client.post(f"/add/show/{ticket}").status_code == 200
    assert frame.sent[1].payload == command.payload
    assert frame.library.count() == 1


def test_a_photo_that_was_there_already_can_be_shown_too(client, frame):
    first = add(client).json()
    client.post(f"/add/show/{first['ticket']}")
    second = add(client, "again.jpg").json()
    assert second["status"] == "duplicate"
    client.post(f"/add/show/{second['ticket']}")
    assert frame.sent[0].payload == frame.sent[1].payload


def test_only_a_ticket_shows_a_photo(client, frame):
    client.post(f"/add/show/{add(client).json()['ticket']}")
    number = frame.sent.pop().payload["id"]
    for guess in (str(number), "nonsense", "..%2F..%2Fetc"):
        assert client.post(f"/add/show/{guess}").status_code in (404, 405)
    assert frame.sent == []


def test_a_picture_the_owner_removed_stays_away(client, frame):
    ticket = add(client).json()["ticket"]
    client.post(f"/add/show/{ticket}")
    frame.library.mark_held(frame.sent.pop().payload["id"], "abc")
    reply = client.post(f"/add/show/{ticket}")
    assert reply.status_code == 409 and "removed" in reply.json()["detail"]
    assert frame.sent == []


def test_a_photo_that_has_gone_says_so(client, frame, config):
    ticket = add(client).json()["ticket"]
    os.remove(os.path.join(config.library.picture_folders[0], "Upload", "beach.jpg"))
    assert client.post(f"/add/show/{ticket}").status_code == 409
    assert frame.sent == []


def test_a_linked_picture_folder_does_not_make_two_pictures(tmp_path, config, frame):
    real = tmp_path / "disk"
    real.mkdir()
    link = tmp_path / "Linked"
    link.symlink_to(real)
    config.library.picture_folders = [str(link)]
    frame.scanner = Scanner(frame.library, [str(link)])
    client = TestClient(HttpServer(frame, config.http).api)
    client.post(f"/add/show/{add(client).json()['ticket']}")
    assert len(frame.sent) == 1
    frame.scanner.scan()
    assert frame.library.count() == 1
    elsewhere = str(tmp_path / "other" / "a.jpg")
    assert intake.library_path(config, elsewhere) == elsewhere


# -- controlling the slideshow -------------------------------------------------

def test_the_buttons(client, frame):
    for button in ("previous", "next", "pause", "resume"):
        assert client.post(f"/add/control/{button}").status_code == 200
    assert [c.action for c in frame.sent] == [
        Action.PREVIOUS, Action.NEXT, Action.PAUSE, Action.RESUME]
    assert frame.sent[2].payload == {"seconds": 600}


@pytest.mark.parametrize("button", ["delete", "shutdown", "restart", "display_off",
                                    "jump", "set_config", "toggle_pause"])
def test_no_other_buttons(client, frame, button):
    assert client.post(f"/add/control/{button}", json={"id": 1}).status_code == 404
    assert frame.sent == []


def test_the_owner_can_keep_the_buttons_to_himself(client, frame, config):
    config.guest.allow_controls = False
    assert client.get("/add/status").json()["controls"] is False
    assert client.post("/add/control/pause").status_code == 403
    assert frame.sent == []
    # Adding a photograph and seeing it still works.
    assert client.post(f"/add/show/{add(client).json()['ticket']}").status_code == 200


# -- a pause that ends ---------------------------------------------------------

@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = 1000.0
    monkeypatch.setattr("picframe3.app.time.monotonic", lambda: Clock.now)
    return Clock


def press(frame, action, seconds=None):
    asyncio.run(frame.handle(Command(action, {"seconds": seconds} if seconds else {})))


def test_a_guests_pause_ends_by_itself(frame, clock):
    press(frame, Action.PAUSE, 600)
    assert frame.paused and frame.pause_left == 600
    clock.now += 599
    frame._end_timed_pause(clock.now)
    assert frame.sent == []
    clock.now += 1
    frame._end_timed_pause(clock.now)
    frame._end_timed_pause(clock.now)
    assert [c.action for c in frame.sent] == [Action.RESUME]
    press(frame, Action.RESUME)
    assert not frame.paused and frame.pause_left is None


def test_an_ordinary_pause_has_no_end(frame, clock):
    press(frame, Action.PAUSE)
    clock.now += 10_000_000
    frame._end_timed_pause(clock.now)
    assert frame.paused and frame.pause_left is None and frame.sent == []


def test_a_guest_cannot_put_an_end_to_the_owners_pause_by_pausing(frame, clock):
    press(frame, Action.PAUSE)
    press(frame, Action.PAUSE, 600)
    assert frame.paused and frame.pause_left is None


def test_pausing_again_starts_the_ten_minutes_afresh(frame, clock):
    press(frame, Action.PAUSE, 600)
    clock.now += 400
    press(frame, Action.PAUSE, 600)
    assert frame.pause_left == 600


def test_the_owners_pause_outlasts_a_guests(frame, clock):
    press(frame, Action.PAUSE, 600)
    press(frame, Action.PAUSE)
    assert frame.paused and frame.pause_left is None


def test_resuming_forgets_the_end(frame, clock):
    press(frame, Action.PAUSE, 600)
    press(frame, Action.TOGGLE_PAUSE)
    press(frame, Action.PAUSE)
    assert frame.pause_left is None


@pytest.mark.parametrize("seconds", ["soon", -5, float("inf"), float("nan"), [1]])
def test_nonsense_for_a_length_is_an_ordinary_pause(frame, clock, seconds):
    press(frame, Action.PAUSE, seconds)
    assert frame.paused and frame.pause_left is None


# -- the owner's side ----------------------------------------------------------

def test_the_code_leads_to_the_page(config):
    pytest.importorskip("segno")
    config.http.host = "192.168.1.20"
    info = phone.guest_info(config)
    assert info["url"] == "http://192.168.1.20:9000/add"
    assert info["qr"].startswith("<svg")
    assert info["name_url"] == ""        # it does not answer to its name then
    card = phone.guest_card(config)
    assert "<svg" in card and "192.168.1.20:9000/add" in card


def test_the_card_also_has_the_name_to_type(config, monkeypatch):
    pytest.importorskip("segno")
    monkeypatch.setattr(phone, "lan_address", lambda host="": "192.168.1.20")
    monkeypatch.setattr(phone.socket, "gethostname", lambda: "FnatenFrame26")
    assert "http://fnatenframe26.local:9000/add" in phone.guest_card(config)


def test_no_card_without_an_address(config):
    config.http.host = "127.0.0.1"
    assert phone.guest_info(config)["qr"] == ""
    assert "no code to print" in phone.guest_card(config)


def test_the_card_in_the_settings_says_what_guests_can_do(config):
    def said():
        return {j["name"]: j["state"] for j in uischema.jobs(config)}["guest"]
    assert "pause the slideshow" in said() and "open the settings too" in said()
    config.http.auth_user = "owner"
    config.guest.allow_controls = False
    assert said() == "On · guests can add photos"
    config.guest.enabled = False
    assert said().startswith("Off")
