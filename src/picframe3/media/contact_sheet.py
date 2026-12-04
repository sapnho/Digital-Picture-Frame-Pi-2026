"""Twenty pictures on one numbered sheet, for an assistant to look at.

One image instead of twenty is most of what makes tagging a whole library with
an assistant affordable: it reads the sheet once, and the numbers in the
corners are how it says which picture it means.  The cells are drawn from the
same preview renderer as the web page's thumbnails, so a portrait photograph
is upright here too and a video shows its poster frame.
"""

from __future__ import annotations

import io
import logging
from collections.abc import Sequence

from .preview import render_preview

_log = logging.getLogger(__name__)

#: Five across: four rows of five fill a sheet whose long edge is 1568 pixels,
#: the largest an assistant such as Claude reads without scaling it down.
COLUMNS = 5
CELL = 312
GAP = 2
BACKGROUND = (24, 24, 24)


def draw_cell(path: str, is_video: bool) -> bytes | None:
    """One cell's picture, or ``None`` if none can be made."""
    return render_preview(path, is_video, (CELL, CELL), 85)


def contact_sheet(cells: Sequence[tuple[int, bytes]], *, quality: int = 85) -> bytes:
    """A JPEG of the pictures ``(number, jpeg)``, each with its number."""
    from PIL import Image, ImageDraw

    count = max(1, len(cells))
    columns = min(COLUMNS, count)
    rows = (count + COLUMNS - 1) // COLUMNS
    width = columns * CELL + (columns - 1) * GAP
    height = rows * CELL + (rows - 1) * GAP
    sheet = Image.new("RGB", (width, height), BACKGROUND)
    draw = ImageDraw.Draw(sheet)
    font = _font(30)
    for index, (number, data) in enumerate(cells):
        x = (index % COLUMNS) * (CELL + GAP)
        y = (index // COLUMNS) * (CELL + GAP)
        try:
            with Image.open(io.BytesIO(data)) as picture:
                picture = picture.convert("RGB")
                picture.thumbnail((CELL, CELL))
                sheet.paste(picture, (x + (CELL - picture.width) // 2,
                                      y + (CELL - picture.height) // 2))
        except Exception as exc:                      # pragma: no cover - defensive
            _log.debug("cell %s would not draw: %s", number, exc)
        label = str(number)
        box = draw.textbbox((0, 0), label, font=font)
        w, h = box[2] - box[0], box[3] - box[1]
        pad = 6
        draw.rectangle((x, y, x + w + 2 * pad, y + h + 2 * pad + 4), fill=(255, 214, 0))
        draw.text((x + pad - box[0], y + pad - box[1] + 2), label, font=font,
                  fill=(0, 0, 0))
    out = io.BytesIO()
    sheet.save(out, "JPEG", quality=quality, optimize=True)
    return out.getvalue()


def _font(size: int):
    from PIL import ImageFont

    for name in ("DejaVuSans-Bold.ttf", "DejaVuSans.ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                 "LiberationSans-Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:                                # pragma: no cover - old Pillow
        return ImageFont.load_default()
