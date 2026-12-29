"""Builders for the standard overlay layers: info bar, clock, notices.

Each returns a PIL RGBA image plus where to put it, which the renderer uploads
as a texture.  Kept separate from the renderer so the layouts can be unit
tested without a GL context.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from PIL import Image

from . import textstyle
from .textstyle import TextStyle

_log = logging.getLogger(__name__)

DEFAULT_SEPARATOR = "  ·  "

#: Every caption element picframe3 knows how to write, with the wording the
#: settings page uses.  The frame writes the chosen elements in the order the
#: user puts them in, which is why ``viewer.show_text`` is a list and not a
#: set of switches.
CAPTION_FIELDS: tuple[tuple[str, str], ...] = (
    ("title",    "Title"),
    ("caption",  "Caption or description"),
    ("name",     "File name"),
    ("date",     "Date taken"),
    ("location", "Place"),
    ("folder",   "Folder"),
    ("camera",   "Camera"),
    ("exposure", "Exposure (f-stop, speed, ISO, focal length)"),
)

#: Just the names, for validation.
CAPTION_FIELD_NAMES = tuple(name for name, _ in CAPTION_FIELDS)


#: What can be behind the caption, with the wording the settings page uses.
TEXT_BACKGROUNDS: tuple[tuple[str, str], ...] = (
    ("gradient", "The lower edge of the picture gets darker"),
    ("box", "A dark box behind the words"),
)

#: The same for the clock, which can sit in any corner: a darker edge is no
#: use to it.
CLOCK_BACKGROUNDS: tuple[tuple[str, str], ...] = (
    ("none", "Nothing"),
    ("box", "A dark box behind the time"),
)

#: Where the clock goes when the configured position makes no sense.
DEFAULT_POSITION = "TR"


def normalise_position(position: str, default: str = DEFAULT_POSITION) -> str:
    """One of TL TC TR BL BC BR, whatever the configuration file said.

    The layout code indexes ``position[0]`` and ``position[1]``, so an empty
    string or a stray "top-right" from a hand-edited config used to take the
    draw path down with an IndexError -- several frames after the setting was
    changed, which makes it look like anything but a bad value.  Configuration
    is validated elsewhere; the draw path still has to survive what reaches it.
    """
    value = str(position or "").strip().upper()
    if len(value) == 2 and value[0] in "TB" and value[1] in "LCR":
        return value
    _log.warning("unusable overlay position %r; using %s", position, default)
    return default


@dataclass
class Placement:
    image: Image.Image
    x: int
    y: int


def info_bar(
    lines: Sequence[str] | Sequence[Sequence[str]],
    screen: tuple[int, int],
    style: TextStyle,
    *,
    scrim_fraction: float = 0.26,
    scrim_opacity: float = 0.55,
    separator: str | None = None,
    background: str = "gradient",
    pictures: Sequence[tuple[float, float]] | None = None,
) -> Placement | None:
    """Caption block anchored to the bottom of the screen.

    ``background`` is what sets it off from the picture: ``gradient`` darkens
    the bottom of the screen, most at the very edge, ``box`` puts a dark box
    just behind the words.  ``scrim_opacity`` is how dark either one is.

    ``pictures`` says where the two pictures of a pair are, as fractions of the
    screen's width.  Without it each is taken to be in the middle of its half,
    which for a pair standing close together in a mat it is not (issue #42).

    ``lines`` is either a list of strings (one caption across the full width)
    or a list of *two* such lists, in which case each caption is centred under
    its own half of a portrait pair -- two photographs side by side deserve two
    captions, not one describing only the left-hand picture.
    """
    columns = _as_columns(lines)
    joiner = DEFAULT_SEPARATOR if separator is None else separator
    texts = [joiner.join(t for t in col if t) for col in columns]
    if not any(texts):
        return None

    w, h = screen
    paired = len(texts) > 1
    centres, widths = [w // 2], [w - style.margin_x]
    if paired:
        centres, widths = _under_pictures(pictures, w, style)
    bodies = [
        textstyle.render_text(text, style, max_width=max(80, width),
                              align="C" if paired else None) if text else None
        for text, width in zip(texts, widths, strict=True)
    ]
    rendered = [b for b in bodies if b is not None]
    if not rendered:
        return None

    band_h = min(h, max(b.height for b in rendered) + style.margin_y * 2)
    layer = Image.new("RGBA", (w, band_h), (0, 0, 0, 0))
    boxed = background == "box"
    if scrim_opacity > 0 and not boxed:
        layer = Image.alpha_composite(
            layer,
            textstyle.scrim((w, band_h), height_fraction=1.0, opacity=scrim_opacity),
        )

    for index, body in enumerate(bodies):
        if body is None:
            continue
        if paired:
            x = centres[index] - body.width // 2
        else:
            justify = style.justify.upper()
            if justify == "C":
                x = (w - body.width) // 2
            elif justify == "R":
                x = w - body.width - style.margin_x
            else:
                x = style.margin_x
        # Side by side, both end at the bottom, so that a short caption stays
        # where captions always are when the one beside it needs three lines.
        x, y = max(0, min(x, w - body.width)), (
            max(0, band_h - style.margin_y - body.height) if paired
            else (band_h - body.height) // 2)
        if boxed and scrim_opacity > 0:
            _box_behind(layer, _caption_area(body, x, y, style), style.size, scrim_opacity)
        layer.alpha_composite(body, (x, y))
    return Placement(layer, 0, h - band_h)


def _under_pictures(pictures: Sequence[tuple[float, float]] | None, w: int,
                    style: TextStyle) -> tuple[list[int], list[int]]:
    """The centre of each caption of a pair, and how wide it may get.

    As wide as it can be around its own centre without passing the middle of
    the gap between the pictures, where the other caption's room begins.
    """
    if not pictures or len(pictures) != 2:
        pictures = [(0.0, 0.5), (0.5, 1.0)]
    middle = (pictures[0][1] + pictures[1][0]) / 2 * w
    centres, widths = [], []
    for index, (left, right) in enumerate(pictures):
        centre = (left + right) / 2 * w
        outside = (centre if index == 0 else w - centre) - style.margin_x / 2
        inside = abs(middle - centre) - style.size * 0.6      # the box needs some
        centres.append(round(centre))
        widths.append(int(2 * min(outside, inside)))
    return centres, widths


def _caption_area(body: Image.Image, x: int, y: int,
                  style: TextStyle) -> tuple[int, int, int, int]:
    """Where the lines of a rendered caption are, without the room around them.

    From the font's own measures rather than from the ink, so that the box is
    the same height whether or not a caption happens to have a "g" in it.
    """
    pad = int(style.shadow_radius * 3) if style.shadow else 2
    ascent, descent = style.font.getmetrics()
    # The last line carries the line spacing below it.
    below = int((ascent + descent) * (style.line_spacing - 1))
    return (x + pad, y + pad, x + body.width - pad, y + body.height - pad - below)


def _box_behind(layer: Image.Image, area: tuple[int, int, int, int],
                size: int, opacity: float) -> None:
    """Draw the dark box for the words in ``area``, kept inside ``layer``."""
    dx, dy = max(4, round(size * 0.45)), max(2, round(size * 0.16))
    left, top = max(0, area[0] - dx), max(0, area[1] - dy)
    right, bottom = min(layer.width, area[2] + dx), min(layer.height, area[3] + dy)
    if right > left and bottom > top:
        layer.alpha_composite(
            textstyle.box((right - left, bottom - top), opacity=opacity,
                          radius=max(2, round(size * 0.22))), (left, top))


def _as_columns(lines) -> list[list[str]]:
    items = list(lines or [])
    if items and all(isinstance(item, (list, tuple)) for item in items):
        return [list(col) for col in items][:2]
    return [[str(item) for item in items]]


def clock(
    screen: tuple[int, int],
    style: TextStyle,
    *,
    fmt: str = "%H:%M",
    extra: str = "",
    position: str = "TR",
    offset_pct: tuple[float, float] = (3.0, 3.0),
    now: float | None = None,
    extra_scale: float = 0.34,
    background: str = "none",
    background_opacity: float = 0.5,
) -> Placement | None:
    """Large time readout.  ``position`` is one of TL TC TR BL BC BR.

    ``extra`` is a second line — a weather summary, a countdown, whatever
    writes to the file — and it is set much smaller than the time.  Matching
    the clock's size, as picframe did, puts a sentence across the picture in
    120-point type.

    ``background="box"`` puts the caption's dark box behind both lines.  The
    time stays exactly where it is without one.
    """
    position = normalise_position(position)
    align = _align_for(position)
    text = datetime.fromtimestamp(now or time.time()).strftime(fmt)
    w, h = screen
    body = _clock_face(text, extra, style, w, align, extra_scale)
    if body is None:
        return None

    dx = int(w * offset_pct[0] / 100)
    dy = int(h * offset_pct[1] / 100)
    horiz, vert = position[1].upper(), position[0].upper()
    if horiz == "L":
        x = dx
    elif horiz == "C":
        x = (w - body.width) // 2
    else:
        x = w - body.width - dx
    y = dy if vert == "T" else h - body.height - dy
    if background != "box" or background_opacity <= 0:
        return Placement(body, x, y)

    # From the ink this time: a time is all tall digits, and the room a font
    # keeps above and below them would make the box look lopsided.  The same
    # face without its shadow is what says where the ink is.
    bare = _clock_face(text, extra, replace(style, shadow_opacity=0.0, opacity=1.0),
                       w, align, extra_scale)
    ink = bare.getbbox() if bare is not None else None
    if ink is None:
        return Placement(body, x, y)
    pad = max(6, round(style.size * 0.2))
    left, top = max(0, x + ink[0] - pad), max(0, y + ink[1] - pad)
    right, bottom = min(w, x + ink[2] + pad), min(h, y + ink[3] + pad)
    # The layer has to hold the box and the shadow of the digits, whichever
    # reaches further.
    ox, oy = min(left, x), min(top, y)
    layer = Image.new("RGBA", (max(right, x + body.width) - ox,
                               max(bottom, y + body.height) - oy), (0, 0, 0, 0))
    if right > left and bottom > top:
        layer.alpha_composite(
            textstyle.box((right - left, bottom - top), opacity=background_opacity,
                          radius=max(2, round(style.size * 0.12))), (left - ox, top - oy))
    layer.alpha_composite(body, (x - ox, y - oy))
    return Placement(layer, ox, oy)


def _clock_face(text: str, extra: str, style: TextStyle, w: int, align: str,
                extra_scale: float) -> Image.Image | None:
    """The time, with the small second line under it if there is one."""
    face = textstyle.render_text(text, style, max_width=w, align=align)
    if face is None:
        return None

    body = face
    if extra:
        small = replace(style, size=max(11, int(style.size * extra_scale)))
        caption = textstyle.render_text(extra, small, max_width=int(w * 0.45),
                                        align=align)
        if caption is not None:
            gap = max(2, style.size // 12)
            width = max(face.width, caption.width)
            body = Image.new("RGBA", (width, face.height + gap + caption.height),
                             (0, 0, 0, 0))
            body.alpha_composite(face, (_offset(width, face.width, align), 0))
            body.alpha_composite(caption,
                                 (_offset(width, caption.width, align),
                                  face.height + gap))
    return body


def qr_code(
    text: str,
    screen: tuple[int, int],
    *,
    floor: int | None = None,
    top: bool = False,
    share: float = 0.18,
) -> Placement:
    """A QR code on a white card, at the right-hand edge.

    ``share`` is how much of the screen's shorter side it takes.  ``floor`` is
    the row it has to stay above -- the top of the caption band, whose dark
    gradient over the code would cost it the contrast a camera needs.  ``top``
    puts it in the upper corner instead, for a clock at the bottom right.
    """
    import segno  # only a frame that uses it needs it

    w, h = screen
    # Four modules of white all round are part of the code, not decoration.
    rows = [list(row) for row in segno.make(text, micro=False, error="l")
            .matrix_iter(scale=1, border=4)]
    side = len(rows)
    code = Image.new("L", (side, side), 255)
    code.putdata([0 if dark else 255 for row in rows for dark in row])
    # Whole pixels per module, or the edges blur.
    scale = max(2, int(min(w, h) * share) // side)
    code = code.resize((side * scale, side * scale), Image.NEAREST).convert("RGBA")

    margin = int(min(w, h) * 0.03)
    bottom = h if floor is None else max(0, min(h, floor))
    y = margin if top else max(margin, bottom - margin - code.height)
    return Placement(code, w - code.width - margin, y)


def _offset(total: int, part: int, align: str) -> int:
    if align == "R":
        return total - part
    if align == "C":
        return (total - part) // 2
    return 0


def _align_for(position: str) -> str:
    return {"L": "L", "C": "C", "R": "R"}.get(normalise_position(position)[1], "L")


def notice(
    text: str,
    screen: tuple[int, int],
    style: TextStyle,
) -> Placement | None:
    """Transient centred message: PAUSED, display off, errors."""
    body = textstyle.render_text(text, style, max_width=int(screen[0] * 0.8), align="C")
    if body is None:
        return None
    return Placement(body, (screen[0] - body.width) // 2, (screen[1] - body.height) // 2)


def format_info_lines(
    meta,
    fields: Iterable[str],
    *,
    date_format: str = "%-d %B %Y",
    location: str | None = None,
    paused: bool = False,
) -> list[str]:
    """Pick and format the metadata fields the user asked to see."""
    import os

    out: list[str] = []
    for field_name in fields:
        value: str | None = None
        if field_name == "title":
            value = meta.title
        elif field_name == "caption":
            value = meta.caption
        elif field_name == "name":
            value = os.path.splitext(os.path.basename(meta.path))[0]
        elif field_name == "folder":
            value = os.path.basename(os.path.dirname(meta.path))
        elif field_name == "date" and meta.taken_at:
            try:
                value = datetime.fromtimestamp(meta.taken_at).strftime(date_format)
            except ValueError:  # %-d is not portable everywhere
                value = datetime.fromtimestamp(meta.taken_at).strftime("%d %B %Y")
        elif field_name == "location":
            value = location
        elif field_name == "camera":
            parts = [p for p in (meta.make, meta.model) if p]
            if parts:
                # "Canon Canon EOS R6" -> "Canon EOS R6"
                if len(parts) == 2 and parts[1].lower().startswith(parts[0].lower()):
                    parts = [parts[1]]
                value = " ".join(parts)
        elif field_name == "exposure":
            bits = []
            if meta.f_number:
                bits.append(f"f/{meta.f_number:g}")
            if meta.exposure_time:
                bits.append(meta.exposure_time)
            if meta.iso:
                bits.append(f"ISO {meta.iso}")
            if meta.focal_length:
                bits.append(f"{meta.focal_length:g}mm")
            value = " ".join(bits) or None
        if value:
            out.append(value.strip())
    if paused:
        out.append("PAUSED")
    return out
