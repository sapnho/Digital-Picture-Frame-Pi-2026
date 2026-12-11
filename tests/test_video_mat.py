"""Videos in a mat, like photographs (issue #27, viewer.mat_videos)."""

import time
import types

import numpy as np
import pytest
from conftest import needs_gl
from PIL import Image

from picframe3.media import mat as mat_module
from picframe3.media.loader import SlideLoader
from picframe3.media.metadata import PhotoMeta
from picframe3.media.prepare import PrepareOptions, video_gets_mat, video_mat

SCREEN = (320, 180)


def _opts(**kw):
    kw.setdefault("mat_style", mat_module.MatStyle(
        style="double", texture=False,
        outer_color=(235, 232, 225), inner_color=(40, 40, 40)))
    return PrepareOptions(**kw)


def _video(width=1080, height=1920, path="/x/clip.mp4"):
    return PhotoMeta(path=path, width=width, height=height, is_video=True)


# -- when a video gets a mat -------------------------------------------------

def test_off_by_default():
    assert _opts().mat_videos is False
    assert not video_gets_mat(_video(), SCREEN, _opts(fit="mat"))

    from picframe3.config import ViewerConfig
    assert ViewerConfig().mat_videos is False


def test_fit_mat_mats_every_video():
    assert video_gets_mat(_video(), SCREEN, _opts(fit="mat", mat_videos=True))
    assert video_gets_mat(_video(1920, 1080), SCREEN, _opts(fit="mat", mat_videos=True))


def test_fit_auto_follows_the_photo_rules():
    opts = _opts(fit="auto", mat_videos=True, fit_choices=("mat",))
    assert video_gets_mat(_video(1080, 1920), SCREEN, opts)        # upright: matted
    assert not video_gets_mat(_video(1920, 1080), SCREEN, opts)    # screen-shaped: not
    blur = _opts(fit="auto", mat_videos=True, fit_choices=("blur",))
    assert not video_gets_mat(_video(1080, 1920), SCREEN, blur)


def test_other_fits_and_unknown_sizes_play_as_before():
    assert not video_gets_mat(_video(), SCREEN, _opts(fit="cover", mat_videos=True))
    assert not video_gets_mat(_video(), SCREEN, _opts(fit="contain", mat_videos=True))
    assert not video_gets_mat(_video(0, 0), SCREEN, _opts(fit="mat", mat_videos=True))


def test_an_upright_clip_by_its_rotation_tag_counts_as_upright():
    clip = PhotoMeta(path="/x/phone.mp4", width=1920, height=1080, orientation=6,
                     is_video=True)
    opts = _opts(fit="auto", mat_videos=True)
    assert video_gets_mat(clip, SCREEN, opts)


# -- the mat and its window ---------------------------------------------------

def test_the_window_is_where_the_poster_sits():
    poster = Image.new("RGB", (90, 160), (200, 30, 30))
    image = video_mat(_video(), poster, SCREEN, _opts(fit="mat", mat_videos=True))
    assert image.size == SCREEN
    assert image.info["picframe3_fit"] == "mat"
    fx, fy, fw, fh = image.info["picframe3_window"]
    x, y = round(fx * SCREEN[0]), round(fy * SCREEN[1])
    w, h = round(fw * SCREEN[0]), round(fh * SCREEN[1])
    assert 0 < w < SCREEN[0] and 0 < h < SCREEN[1]
    assert abs(w / h - 90 / 160) < 0.05                   # the clip's shape
    px = np.asarray(image)
    inside = px[y + 3:y + h - 3, x + 3:x + w - 3]
    assert (abs(inside.astype(int) - (200, 30, 30)) < 40).all()
    assert not (abs(px[2, 2].astype(int) - (200, 30, 30)) < 40).all()   # mat


def test_without_a_poster_the_window_is_black():
    image = video_mat(_video(), None, SCREEN, _opts(fit="mat", mat_videos=True))
    fx, fy, fw, fh = image.info["picframe3_window"]
    cx = round((fx + fw / 2) * SCREEN[0])
    cy = round((fy + fh / 2) * SCREEN[1])
    assert max(image.getpixel((cx, cy))) < 10


def test_the_loader_mats_a_video_and_asks_for_a_poster_of_its_shape(monkeypatch):
    from picframe3.media import video as video_module

    asked = []

    def fake_poster(path, size, **kw):
        asked.append(size)
        return Image.new("RGB", size, (10, 120, 10))

    monkeypatch.setattr(video_module, "poster_frame", fake_poster)
    loader = SlideLoader(SCREEN, _opts(fit="mat", mat_videos=True), workers=1)
    try:
        prepared = loader._prepare_sync([_video()])
    finally:
        loader.close() if hasattr(loader, "close") else None
    assert prepared.is_video and prepared.video_path == "/x/clip.mp4"
    assert prepared.video_window is not None
    assert prepared.fit == "mat"
    w, h = asked[0]
    assert h == 180 and abs(w / h - 1080 / 1920) < 0.05   # no black bars to mat


def test_with_the_setting_off_the_loader_does_what_it_did(monkeypatch):
    from picframe3.media import video as video_module

    asked = []
    monkeypatch.setattr(video_module, "poster_frame",
                        lambda path, size, **kw: asked.append(size) or Image.new("RGB", size))
    loader = SlideLoader(SCREEN, _opts(fit="mat"), workers=1)
    prepared = loader._prepare_sync([_video()])
    assert prepared.video_window is None
    assert asked == [SCREEN]


# -- drawing the film into the window -------------------------------------------

@pytest.fixture
def gl_backend():
    from picframe3.gfx import create_backend

    backend = create_backend("headless", width=SCREEN[0], height=SCREEN[1])
    backend.make_current()
    yield backend
    backend.close()


@needs_gl
def test_each_frame_goes_into_the_window_and_the_mat_stays(gl_backend):
    from picframe3.gfx import Renderer, Slide, Texture

    poster = Image.new("RGB", (90, 160), (200, 30, 30))
    image = video_mat(_video(), poster, SCREEN, _opts(fit="mat", mat_videos=True))
    window = image.info["picframe3_window"]
    renderer = Renderer(gl_backend)
    renderer.show(Slide(Texture.from_image(image, srgb=True, mipmap=False), fit="cover"))
    renderer.draw()
    before = gl_backend.read_pixels().copy()

    # A frame as the player hands it over: RGBA, top row first.  Top half
    # green, bottom half a mid blue, to see both the flip and the colours.
    fw, fh = 54, 96
    frame = np.zeros((fh, fw, 4), dtype=np.uint8)
    frame[: fh // 2] = (20, 220, 40, 255)
    frame[fh // 2:] = (90, 60, 180, 255)
    assert renderer.paint_video(renderer.current, frame.tobytes(), fw, fh, window)
    renderer.draw()
    after = gl_backend.read_pixels()

    x0, y0, ww, wh = (round(window[0] * SCREEN[0]), round(window[1] * SCREEN[1]),
                      round(window[2] * SCREEN[0]), round(window[3] * SCREEN[1]))
    cx = x0 + ww // 2
    top = after[y0 + wh // 4, cx, :3].astype(int)
    bottom = after[y0 + 3 * wh // 4, cx, :3].astype(int)
    assert (abs(top - (20, 220, 40)) <= 3).all(), top           # colours unchanged
    assert (abs(bottom - (90, 60, 180)) <= 3).all(), bottom     # and the right way up
    # The mat around the window is untouched.
    for y, x in ((3, 3), (SCREEN[1] - 4, SCREEN[0] - 4), (y0 + wh // 2, x0 - 15),
                 (y0 + wh // 2, x0 + ww + 15)):
        assert (abs(after[y, x, :3].astype(int) - before[y, x, :3].astype(int)) <= 1).all()
    renderer.close()


@needs_gl
def test_a_turned_frame_still_draws_into_the_window(gl_backend):
    from picframe3.gfx import Renderer, Slide, Texture

    image = video_mat(_video(), None, (180, 320), _opts(fit="mat", mat_videos=True))
    window = image.info["picframe3_window"]
    renderer = Renderer(gl_backend)
    renderer.rotate = 90
    renderer.show(Slide(Texture.from_image(image, srgb=True, mipmap=False), fit="cover"))
    frame = np.full((32, 18, 4), (250, 250, 250, 255), dtype=np.uint8)
    assert renderer.paint_video(renderer.current, frame.tobytes(), 18, 32, window)
    renderer.draw()
    shot = renderer.capture() if hasattr(renderer, "capture") else gl_backend.read_pixels()
    h, w = shot.shape[:2]
    assert shot[h // 2, w // 2, :3].min() > 240
    renderer.close()


# -- the slideshow side --------------------------------------------------------

class _Texture:
    def __init__(self):
        self.updated = None

    def update(self, data, w, h):
        self.updated = (w, h)


class _Slide:
    def __init__(self, meta):
        self.meta = meta
        self.texture = _Texture()
        self.flip_v = False
        self.fit = "cover"
        self.kenburns = False
        self.started = time.monotonic()
        self.duration = 0.0


class _Renderer:
    def __init__(self, slide, works=True):
        self.current = slide
        self.in_transition = False
        self.works = works
        self.painted = []

    def paint_video(self, slide, data, w, h, window):
        self.painted.append((w, h, window))
        return self.works


class _Player:
    playing = True
    paused = False
    position = 1.0
    duration = 10.0
    loop = False
    max_seconds = 0.0
    elapsed = 1.0
    fit = "contain"

    def poll(self):
        return types.SimpleNamespace(data=b"\0" * 16, width=2, height=2)


def _frame_with(slide, works=True):
    from picframe3.app import PicFrame
    from picframe3.config import Config

    frame = PicFrame(Config())
    frame.renderer = _Renderer(slide, works)
    frame.video = _Player()
    frame._video_started = True
    return frame


def test_a_matted_video_is_painted_into_its_window():
    meta = types.SimpleNamespace(is_video=True, video_path="/x/c.mp4",
                                 video_window=(0.3, 0.1, 0.4, 0.8))
    slide = _Slide(meta)
    frame = _frame_with(slide)
    frame._tick_video()
    assert frame.renderer.painted == [(2, 2, (0.3, 0.1, 0.4, 0.8))]
    assert slide.texture.updated is None and slide.flip_v is False


def test_if_the_gpu_will_not_draw_into_the_mat_the_film_plays_full_screen():
    meta = types.SimpleNamespace(is_video=True, video_path="/x/c.mp4",
                                 video_window=(0.3, 0.1, 0.4, 0.8))
    slide = _Slide(meta)
    frame = _frame_with(slide, works=False)
    frame._tick_video()
    assert slide.texture.updated == (2, 2) and slide.flip_v is True
    assert meta.video_window is None                    # not tried again
    frame._tick_video()
    assert len(frame.renderer.painted) == 1


def test_an_unmatted_video_plays_as_before():
    meta = types.SimpleNamespace(is_video=True, video_path="/x/c.mp4")
    slide = _Slide(meta)
    frame = _frame_with(slide)
    frame._tick_video()
    assert frame.renderer.painted == []
    assert slide.texture.updated == (2, 2) and slide.fit == "contain"
