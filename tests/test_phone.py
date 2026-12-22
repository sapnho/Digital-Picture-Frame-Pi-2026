"""The QR code of a paused frame, and the page it opens (issue #36)."""

import os
from types import SimpleNamespace

import pytest

from picframe3 import phone
from picframe3.config import HttpConfig
from picframe3.gfx import overlays

pytest.importorskip("segno")


# -- the address -----------------------------------------------------------

def test_a_frame_that_only_talks_to_itself_has_no_address_for_a_phone():
    for host in ("127.0.0.1", "localhost", "::1", "[::1]"):
        assert phone.lan_address(host) == ""


def test_a_chosen_address_is_the_one_in_the_code():
    config = HttpConfig(host="192.168.1.20", port=9001)
    assert phone.page_url(config, [12]) == "http://192.168.1.20:9001/save/12"
    assert phone.page_url(config, [12, 34]) == "http://192.168.1.20:9001/save/12-34"
    assert phone.page_url(HttpConfig(host="fd00::5"), [1]) == "http://[fd00::5]:9000/save/1"


def test_no_link_without_a_web_interface_a_picture_or_a_network(monkeypatch):
    assert phone.page_url(HttpConfig(enabled=False, host="192.168.1.20"), [1]) == ""
    assert phone.page_url(HttpConfig(host="192.168.1.20"), []) == ""

    class NoRoute:
        def __init__(self, *a):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def connect(self, target):
            raise OSError("Network is unreachable")

    monkeypatch.setattr(phone.socket, "socket", NoRoute)
    assert phone.page_url(HttpConfig(), [1]) == ""


@pytest.mark.parametrize("text", ["", "a", "1-", "-1", "1-2-3", "1/2", "../1", "1" * 40, "٣"])
def test_only_our_own_page_addresses_are_read(text):
    assert phone.parse_ids(text) == []


def test_page_addresses_are_read_back():
    assert phone.parse_ids("12") == [12]
    assert phone.parse_ids("12-34") == [12, 34]
    assert phone.parse_ids("12-12") == [12]


# -- the code on the screen ------------------------------------------------

@pytest.mark.parametrize("screen", [(1920, 1080), (3840, 2160), (1080, 1920), (800, 480)])
def test_the_code_sits_in_the_corner_above_the_caption(screen):
    w, h = screen
    placed = overlays.qr_code("http://192.168.178.158:9000/save/12345-12346",
                              screen, floor=h - 120)
    assert placed.x + placed.image.width < w
    assert placed.y + placed.image.height < h - 120
    assert placed.y > 0
    assert placed.image.width < min(w, h) * 0.25
    # The white margin a camera needs, and nothing but black and white.
    assert placed.image.getpixel((0, 0)) == (255, 255, 255, 255)
    assert len(placed.image.getcolors()) == 2


def test_the_code_goes_to_the_top_when_the_corner_is_taken():
    placed = overlays.qr_code("http://192.168.1.2:9000/save/1", (1920, 1080), top=True)
    assert placed.y < 100


# -- when it is shown ------------------------------------------------------

class _Renderer:
    def __init__(self):
        self.overlays = {}
        self.drawn = 0
        self.size = (1920, 1080)
        self.brightness = 1.0

    def set_overlay(self, name, image, *, x=0, y=0, alpha=1.0, z=0):
        self.overlays.pop(name, None)
        if image is not None:
            self.drawn += name == "pause_qr"
            self.overlays[name] = SimpleNamespace(image=image, x=x, y=y, alpha=alpha, z=z)

    def has_overlay(self, name):
        return name in self.overlays

    def overlay_alpha(self, name, alpha):
        self.overlays[name].alpha = alpha


@pytest.fixture
def frame(library):
    from picframe3.app import PicFrame
    from picframe3.config import Config

    config = Config()
    config.http.host = "192.168.1.20"
    config.viewer.pause_qr = True
    config.viewer.overlay_image = ""
    app = PicFrame(config)
    app.renderer = _Renderer()
    app.library = library
    app.pictures = [library.get(i) for i in range(1, 5)]
    app.current = app.pictures[:1]
    return app


def _shown(frame):
    return frame.renderer.overlays.get("pause_qr")


def test_the_code_is_there_only_while_paused(frame):
    frame._tick_overlays(1.0)
    assert _shown(frame) is None
    frame.paused = True
    frame._tick_overlays(2.0)
    assert _shown(frame) is not None and frame._dirty
    frame.paused = False
    frame._tick_overlays(3.0)
    assert _shown(frame) is None


def test_it_is_off_until_somebody_switches_it_on(frame):
    from picframe3.config import Config

    assert Config().viewer.pause_qr is False
    frame.paused = True
    frame.config.viewer.pause_qr = False
    frame._tick_overlays(1.0)
    assert _shown(frame) is None


def test_it_is_drawn_once_and_again_for_another_picture(frame):
    frame.paused = True
    for now in (1.0, 2.0, 20.0, 40.0):
        frame._tick_overlays(now)
    assert frame.renderer.drawn == 1
    before = _shown(frame).image.tobytes()
    frame.current = frame.pictures[1:3]
    frame._tick_overlays(40.1)
    assert frame.renderer.drawn == 2
    assert _shown(frame).image.tobytes() != before
    a, b = frame.current
    assert frame._qr_drawn[0].endswith(f"/save/{a.id}-{b.id}")


def test_it_stays_clear_of_the_caption(frame):
    frame.paused = True
    frame._build_info_overlay(frame.current)
    frame._tick_overlays(1.0)
    code, caption = _shown(frame), frame.renderer.overlays["info"]
    assert code.y + code.image.height < caption.y


def test_a_clock_in_that_corner_sends_it_to_the_top(frame):
    frame.paused = True
    frame.config.viewer.show_clock = True
    frame.config.viewer.clock_position = "BR"
    frame._tick_overlays(1.0)
    assert _shown(frame).y < 100


def test_a_new_address_makes_a_new_code_and_no_address_takes_it_away(frame):
    frame.paused = True
    frame._tick_overlays(1.0)
    frame.config.http.host = "192.168.1.77"
    frame._tick_overlays(10.0)
    assert "192.168.1.77" in frame._qr_drawn[0]
    frame.config.http.host = "127.0.0.1"
    frame._tick_overlays(20.0)
    assert _shown(frame) is None


def test_nothing_on_the_frame_means_no_code(frame):
    frame.paused = True
    frame.current = []
    frame._tick_overlays(1.0)
    assert _shown(frame) is None


# -- the page --------------------------------------------------------------

@pytest.fixture
def client(frame):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from picframe3.control.http import HttpServer

    return TestClient(HttpServer(frame, frame.config.http).api,
                      base_url="http://192.168.1.20:9000")


def test_the_page_shows_the_picture_and_how_to_keep_it(client, frame):
    record = frame.current[0]
    reply = client.get(f"/save/{record.id}")
    assert reply.status_code == 200
    assert reply.headers["content-type"].startswith("text/html")
    assert reply.headers["cache-control"] == "no-store"
    assert f'src="/api/library/photo/{record.id}/file?v=' in reply.text
    assert "Press and hold" in reply.text


def test_a_pair_is_two_pictures_on_one_page(client, frame):
    a, b = frame.pictures[:2]
    text = client.get(f"/save/{a.id}-{b.id}").text
    assert text.count("<figure>") == 2
    assert text.index(f"photo/{a.id}/") < text.index(f"photo/{b.id}/")


def test_a_picture_that_has_gone_says_so(client, frame):
    for address in ("/save/999999", "/save/nonsense"):
        reply = client.get(address)
        assert reply.status_code == 404
        assert "no longer on the frame" in reply.text


def test_a_video_gets_a_player_and_its_own_words():
    clip = SimpleNamespace(id=5, path="/p/clip.mp4", is_video=True, mtime=7.5)
    text = phone.page([clip])
    assert "<video" in text and "Save Video" in text and "Press and hold" not in text


def test_a_file_name_cannot_write_into_the_page():
    nasty = SimpleNamespace(id=5, path='/p/"><script>x</script>.jpg', is_video=False, mtime=1)
    assert "<script" not in phone.page([nasty])


def test_download_sends_the_original_under_its_own_name(client, frame):
    record = frame.current[0]
    shown = client.get(f"/api/library/photo/{record.id}/file")
    assert "content-disposition" not in shown.headers
    saved = client.get(f"/api/library/photo/{record.id}/file?download=1")
    assert saved.headers["content-disposition"].startswith("attachment")
    assert os.path.basename(record.path) in saved.headers["content-disposition"]
    with open(record.path, "rb") as fh:
        assert saved.content == shown.content == fh.read()


def test_a_password_covers_the_page_too(frame):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from picframe3.control.http import HttpServer

    frame.config.http.auth_user, frame.config.http.auth_password = "w", "secret"
    client = TestClient(HttpServer(frame, frame.config.http).api,
                        base_url="http://192.168.1.20:9000")
    address = f"/save/{frame.current[0].id}"
    assert client.get(address).status_code == 401
    assert client.get(address, auth=("w", "secret")).status_code == 200
