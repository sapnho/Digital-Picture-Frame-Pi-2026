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
    assert phone.page_url(config, "Ab-9") == "http://192.168.1.20:9001/save/Ab-9"
    assert phone.page_url(HttpConfig(host="fd00::5"), "x") == "http://[fd00::5]:9000/save/x"


def test_no_link_without_a_web_interface_a_picture_or_a_network(monkeypatch):
    assert phone.page_url(HttpConfig(enabled=False, host="192.168.1.20"), "x") == ""
    assert phone.page_url(HttpConfig(host="192.168.1.20"), "") == ""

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
    assert phone.page_url(HttpConfig(), "x") == ""


# -- the links -------------------------------------------------------------

def test_a_link_lasts_an_hour_after_the_picture_was_last_up():
    now = [100.0]
    links = phone.SaveLinks(clock=lambda: now[0])
    word = links.word(["/p/a.jpg"])
    now[0] += 3000                                # still on the frame
    assert links.word(["/p/a.jpg"]) == word
    now[0] += 3599
    assert links.paths(word) == ("/p/a.jpg",)
    now[0] += 1
    assert links.paths(word) == ()
    assert links.word(["/p/a.jpg"]) != word       # and it does not come back


def test_every_picture_has_a_word_of_its_own_and_nothing_else_opens():
    links = phone.SaveLinks()
    words = {links.word([f"/p/{i}.jpg"]) for i in range(50)}
    assert len(words) == 50 and min(map(len, words)) >= 12
    assert links.paths("") == links.paths("1") == links.paths("/p/1.jpg") == ()


def test_only_so_many_links_are_remembered():
    links = phone.SaveLinks()
    first = links.word(["/p/first.jpg"])
    for i in range(phone.KEEP_LINKS):
        last = links.word([f"/p/{i}.jpg"])
    assert links.paths(first) == () and links.paths(last)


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


def _word(frame):
    """What the code on the screen says, after the last slash."""
    return frame._qr_drawn[0].rsplit("/", 1)[1]


def _scan(frame, *pictures):
    """Pause on these pictures and read the code: the address of the page."""
    frame.current = list(pictures) or frame.current
    frame.paused = True
    frame._tick_overlays(1.0)
    return "/save/" + _word(frame)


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
    assert frame.save_links.paths(_word(frame)) == (a.path, b.path)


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
    page = _scan(frame)
    reply = client.get(page)
    assert reply.status_code == 200
    assert reply.headers["content-type"].startswith("text/html")
    assert reply.headers["cache-control"] == "no-store"
    assert f'src="{page}/1/file"' in reply.text
    assert "Press and hold" in reply.text
    assert "/api/" not in reply.text              # those want the password


def test_a_pair_is_two_pictures_on_one_page(client, frame):
    a, b = frame.pictures[:2]
    page = _scan(frame, a, b)
    text = client.get(page).text
    assert text.count("<figure>") == 2
    assert text.index(f"{page}/1/") < text.index(f"{page}/2/")
    for number, record in ((1, a), (2, b)):
        with open(record.path, "rb") as fh:
            assert client.get(f"{page}/{number}/file").content == fh.read()


def test_one_of_a_pair_that_has_gone_leaves_the_other_where_it_was(client, frame):
    a, b = frame.pictures[:2]
    page = _scan(frame, a, b)
    os.remove(a.path)
    text = client.get(page).text
    assert text.count("<figure>") == 1 and f"{page}/2/file" in text
    assert client.get(f"{page}/1/file").status_code == 404
    assert client.get(f"{page}/2/file").status_code == 200


def test_a_link_that_leads_nowhere_says_so(client, frame):
    _scan(frame)
    for address in ("/save/999999", "/save/nonsense", f"/save/{frame.current[0].id}"):
        reply = client.get(address)
        assert reply.status_code == 404
        assert "no longer works" in reply.text


def test_a_video_gets_a_player_and_its_own_words():
    clip = SimpleNamespace(path="/p/clip.mp4", is_video=True)
    text = phone.page("w", {1: clip})
    assert "<video" in text and "Save Video" in text and "Press and hold" not in text


def test_nothing_from_outside_can_write_into_the_page():
    nasty = SimpleNamespace(path='/p/"><script>x</script>.jpg', is_video=False)
    assert "<script" not in phone.page('"><script>', {1: nasty})


@pytest.mark.parametrize("which", ["library", "link"])
def test_download_sends_the_original_under_its_own_name(client, frame, which):
    record = frame.current[0]
    address = (f"/api/library/photo/{record.id}/file" if which == "library"
               else _scan(frame) + "/1/file")
    shown = client.get(address)
    assert "content-disposition" not in shown.headers
    saved = client.get(address + "?download=1")
    assert saved.headers["content-disposition"].startswith("attachment")
    assert os.path.basename(record.path) in saved.headers["content-disposition"]
    with open(record.path, "rb") as fh:
        assert saved.content == shown.content == fh.read()


# -- with a password on the web interface ------------------------------------

@pytest.fixture
def locked(frame):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from picframe3.control.http import HttpServer

    frame.config.http.auth_user, frame.config.http.auth_password = "w", "secret"
    return TestClient(HttpServer(frame, frame.config.http).api,
                      base_url="http://192.168.1.20:9000")


def test_whoever_scans_the_code_needs_no_password(locked, frame):
    page = _scan(frame)
    for address in (page, page + "/1/file", page + "/1/file?download=1", page + "/1/thumb"):
        assert locked.get(address).status_code == 200, address


def test_the_link_opens_that_picture_and_nothing_else(locked, frame):
    page = _scan(frame)
    for number in (0, 2, 3, -1, frame.pictures[2].id + 10):
        assert locked.get(f"{page}/{number}/file").status_code == 404
        assert locked.get(f"{page}/{number}/thumb").status_code == 404
    for record in frame.pictures:                 # counting through the numbers
        assert locked.get(f"/save/{record.id}").status_code == 404
        assert locked.get(f"/save/{record.id}/1/file").status_code == 404
        assert locked.get(f"/api/library/photo/{record.id}/file").status_code == 401
        assert locked.get(f"/api/library/photo/{record.id}/thumb").status_code == 401
    for address in ("/api/state", "/api/config", "/api/library/photos"):
        assert locked.get(address).status_code == 401, address


def test_the_link_still_works_when_the_slideshow_has_gone_on(locked, frame):
    first = frame.current[0]
    page = _scan(frame)
    frame.paused = False
    frame.current = frame.pictures[1:2]
    frame._tick_overlays(2.0)
    with open(first.path, "rb") as fh:
        assert locked.get(page + "/1/file").content == fh.read()


def test_switching_the_code_off_shuts_the_links(locked, frame):
    page = _scan(frame)
    frame.config.viewer.pause_qr = False
    assert locked.get(page).status_code == 404
    assert locked.get(page + "/1/file").status_code == 404


def test_the_list_of_what_a_link_can_reach(locked):
    """A new address without a login is a decision, not an accident."""
    paths = locked.app.openapi()["paths"]
    assert {p for p in paths if p.startswith("/save")} == {
        "/save/{word}", "/save/{word}/{number}/file", "/save/{word}/{number}/thumb"}
