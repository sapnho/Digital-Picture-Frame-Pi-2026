"""Two portraits side by side: each caption under its own picture, and the
pictures spread evenly over the mat if wanted (issue #42)."""

from __future__ import annotations

import numpy as np
import pytest
from PIL import Image

from picframe3.config import Config
from picframe3.gfx import overlays
from picframe3.gfx.textstyle import TextStyle
from picframe3.media.loader import PreparedSlide
from picframe3.media.mat import STYLES, MatStyle
from picframe3.media.metadata import PhotoMeta
from picframe3.media.prepare import PrepareOptions, prepare

SCREEN = (1920, 1080)
RED, BLUE = (200, 30, 30), (30, 30, 200)
SHAPES = {"alike": ((900, 1200), (900, 1200)), "different": ((900, 1200), (675, 1200)),
          "other way": ((675, 1200), (900, 1200))}


def lay_out(shapes="alike", screen=SCREEN, headroom=1.0, pan=False, style=None, **options):
    sizes = SHAPES[shapes]
    images = [Image.new("RGB", s, c) for s, c in zip(sizes, (RED, BLUE), strict=True)]
    metas = [PhotoMeta(path="a.jpg"), PhotoMeta(path="b.jpg")]
    opts = PrepareOptions(kenburns_headroom=headroom, kenburns_pan=pan,
                          mat_style=style or MatStyle(style="single",
                                                    outer_color=(120, 120, 120)), **options)
    return prepare(metas, screen, opts, images=images)


def seen(image, colour):
    """First and last column of a picture, as fractions, from the pixels."""
    row = np.asarray(image.convert("RGB")).astype(int)[image.height // 2]
    found = np.where(np.abs(row - np.array(colour)).sum(axis=1) < 24)[0]
    return found.min() / image.width, (found.max() + 1) / image.width


@pytest.mark.parametrize("shapes", SHAPES)
@pytest.mark.parametrize("fit", ["mat", "blur", "contain", "cover"])
@pytest.mark.parametrize("headroom", [1.0, 1.12])
def test_the_frame_knows_where_the_two_pictures_are(fit, shapes, headroom):
    image = lay_out(shapes, headroom=headroom, fit=fit)
    slide = PreparedSlide(image=image, metas=[], elapsed=0)
    assert len(slide.columns) == 2
    for column, colour in zip(slide.columns, (RED, BLUE), strict=True):
        assert column == pytest.approx(seen(image, colour), abs=0.006)


def test_one_picture_and_a_moving_pair_have_no_columns():
    one = prepare([PhotoMeta(path="a.jpg")], SCREEN, PrepareOptions(fit="mat"),
                  images=[Image.new("RGB", (900, 1200), RED)])
    assert PreparedSlide(image=one, metas=[], elapsed=0).columns == []
    # Wider than the screen, so the pan carries the two from side to side.
    moving = lay_out(screen=(1300, 1080), pan=True, fit="cover")
    assert moving.width > 1300
    assert PreparedSlide(image=moving, metas=[], elapsed=0).columns == []


def ink(placement):
    """Where the white letters are, left and right of the widest gap."""
    a = np.asarray(placement.image)
    xs = np.where(((a[..., 3] > 200) & (a[..., 0] > 200)).any(axis=0))[0]
    cut = int(np.argmax(np.diff(xs)))
    return (xs[0], xs[cut]), (xs[cut + 1], xs[-1])


@pytest.mark.parametrize("shapes", SHAPES)
@pytest.mark.parametrize("fit", ["mat", "blur"])
def test_each_caption_is_centred_under_its_picture(shapes, fit):
    slide = PreparedSlide(image=lay_out(shapes, fit=fit), metas=[], elapsed=0)
    placed = overlays.info_bar([["Anna, 2024"], ["Ben, 2025"]], SCREEN, TextStyle(size=34),
                               pictures=slide.columns)
    for (left, right), column in zip(ink(placed), slide.columns, strict=True):
        assert (left + right) / 2 == pytest.approx(sum(column) / 2 * SCREEN[0], abs=4)


@pytest.mark.parametrize("shapes", SHAPES)
@pytest.mark.parametrize("spread", [False, True])
def test_long_captions_wrap_before_they_meet(shapes, spread):
    style = MatStyle(style="single", spread_pairs=spread)
    slide = PreparedSlide(image=lay_out(shapes, fit="mat", style=style), metas=[], elapsed=0)
    long = "Praça do Comércio, Santa Maria Maior, Lisbon, Portugal, 12 August 2024 " * 2
    placed = overlays.info_bar([[long], [long]], SCREEN, TextStyle(size=34),
                               background="box", pictures=slide.columns)
    alpha = np.asarray(placed.image)[..., 3].max(axis=0)
    middle = round((slide.columns[0][1] + slide.columns[1][0]) / 2 * SCREEN[0])
    assert alpha[middle] == 0                          # something between the boxes
    assert alpha[0] == 0 and alpha[-1] == 0


def test_last_lines_are_level_when_only_one_caption_wraps():
    a = np.asarray(overlays.info_bar([["Name"], ["Name " * 60]], SCREEN,
                                     TextStyle(size=34)).image)
    white = (a[..., 3] > 200) & (a[..., 0] > 200)
    half = SCREEN[0] // 2
    ends = [np.where(side.any(axis=1))[0].max() for side in (white[:, :half], white[:, half:])]
    assert ends[0] == ends[1]


# -- spread evenly -------------------------------------------------------------

def test_close_together_is_the_default():
    assert Config().viewer.mat_spread_pairs is False
    (_, a), (b, _) = PreparedSlide(image=lay_out(fit="mat"), metas=[], elapsed=0).columns
    assert (b - a) * SCREEN[0] < 30


@pytest.mark.parametrize("shapes", SHAPES)
@pytest.mark.parametrize("style", STYLES)
def test_the_board_is_as_wide_in_all_three_places(style, shapes):
    kw = {"style": style, "bevel_width": 6, "inner_border": 22, "outer_border": 60}
    close = lay_out(shapes, fit="mat", style=MatStyle(**kw)).info["picframe3_windows"]
    image = lay_out(shapes, fit="mat", style=MatStyle(spread_pairs=True, **kw))
    (ax, _, aw, ah), (bx, _, bw, bh) = image.info["picframe3_windows"]
    assert [(aw, ah), (bw, bh)] == [w[2:] for w in close]           # the same size
    # An inner mat is part of the picture to the eye, so it is not board.
    inner = {"double": 22, "double_bevel": 22 + 12, "single_bevel": 6, "float_wrap": 22}
    edge = inner.get(style, 0)
    left, right = ax - edge, SCREEN[0] - (bx + bw) - edge
    between = bx - (ax + aw) - 2 * edge
    assert left == pytest.approx(between, abs=2) and right == pytest.approx(between, abs=2)
    assert between > 0


def test_spreading_never_pushes_the_pictures_off_a_narrow_screen():
    for screen in ((1280, 1024), (800, 480), (1100, 1080)):
        image = lay_out(screen=screen, fit="mat",
                        style=MatStyle(style="double_bevel", spread_pairs=True))
        (ax, _, aw, _), (bx, _, bw, _) = image.info["picframe3_windows"]
        assert 0 <= ax and ax + aw < bx and bx + bw <= screen[0]


def test_a_single_picture_is_not_moved():
    def one(spread):
        return prepare([PhotoMeta(path="a.jpg")], SCREEN,
                       PrepareOptions(fit="mat", mat_style=MatStyle(style="single",
                                                                    spread_pairs=spread)),
                       images=[Image.new("RGB", (900, 1200), RED)])
    assert one(True).tobytes() == one(False).tobytes()
