"""Text rendering for the on-screen overlays.

Text is drawn by Pillow into an RGBA image and uploaded as a texture, rather
than built from a glyph atlas in GL.  A picture frame redraws its caption once
per slide and its clock once per minute, so there is nothing to gain from a GPU
text pipeline -- and Pillow gives real hinting, kerning, and (with libraqm)
shaping for Arabic, Hebrew and Indic scripts, none of which pi3d's
``FixedString`` could do.

Shaping is not the same as having the letters: the main font (DejaVu) has no
Chinese, Japanese, Korean, Thai or Indic glyphs.  Text it cannot draw is drawn
with a fallback font (Noto, see ``FALLBACK_GLOBS``), and CJK text wraps between
characters, since it has no spaces to wrap at.
"""

from __future__ import annotations

import functools
import glob
import logging
import os
import unicodedata
from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageFilter, ImageFont

_log = logging.getLogger(__name__)

#: Searched in order when no font is configured.
FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
)


@functools.lru_cache(maxsize=32)
def load_font(path: str | None, size: int) -> ImageFont.FreeTypeFont:
    candidates: list[str] = []
    if path:
        candidates.append(os.path.expanduser(path))
    candidates.extend(FONT_CANDIDATES)
    for candidate in candidates:
        try:
            return ImageFont.truetype(candidate, size)
        except (OSError, ValueError):
            continue
    _log.warning("no TrueType font found (looked in %s); falling back to the bitmap default",
                 ", ".join(candidates[:3]))
    return ImageFont.load_default(size=size)


def font_available() -> bool:
    return any(os.path.exists(p) for p in FONT_CANDIDATES)


@dataclass
class TextStyle:
    font_path: str | None = None
    size: int = 34
    color: tuple[int, int, int] = (255, 255, 255)
    opacity: float = 1.0
    shadow: bool = True
    shadow_radius: float = 3.0
    shadow_opacity: float = 0.75
    justify: str = "L"                      # L, C, R
    line_spacing: float = 1.25
    margin_x: int = 64
    margin_y: int = 40

    @property
    def font(self) -> ImageFont.FreeTypeFont:
        return load_font(self.font_path, self.size)


# --------------------------------------------------------------------------
# Scripts the main font does not have
#
# One font never covers every script: DejaVu has no Chinese, Japanese, Korean,
# Thai or Indic glyphs, and a missing glyph is drawn as an empty box.  So a
# caption is checked character by character, and what the main font cannot
# draw comes from the first font in FALLBACK_GLOBS that can.
# --------------------------------------------------------------------------

#: Searched, in this order, for characters the main font has no glyph for.
#: Noto Sans first (one file per script in fonts-noto-core), then the CJK
#: collection, then whatever broad fallbacks distributions ship.
FALLBACK_GLOBS = (
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans[A-Z]*-Regular.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    "/usr/share/fonts/truetype/unifont/unifont.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
    "/usr/share/fonts/truetype/wqy/wqy-*.tt[cf]",
)

#: Never a fallback: a monospaced or UI face would look wrong mid-sentence.
_FALLBACK_SKIP = ("Mono", "UI-", "Display", "Looped")


@functools.lru_cache(maxsize=1)
def fallback_paths() -> tuple[str, ...]:
    found: list[str] = []
    for pattern in FALLBACK_GLOBS:
        for path in sorted(glob.glob(pattern)):
            name = os.path.basename(path)
            if path not in found and not any(s in name for s in _FALLBACK_SKIP):
                found.append(path)
    return tuple(found)


# Noto CJK is one collection with a font per region, and the same Han character
# is drawn differently in each (直, 骨, 海 …).  Kana means Japanese and Hangul
# means Korean; Han characters alone could be either, or Chinese, so the
# frame's language (viewer.locale) decides, and Japanese is the default.
_REGION_NAMES = {"JP": "ja", "KR": "ko", "SC": "zh-hans", "TC": "zh-hant", "HK": "zh-hk"}
_han_region = "JP"


def region_for_locale(name: str) -> str:
    """Which Noto CJK region suits a locale name such as ``zh_TW.UTF-8``."""
    lang = name.replace("-", "_").split(".")[0].split("@")[0].lower()
    if lang.startswith("zh"):
        if "hk" in lang or "mo" in lang:
            return "HK"
        if "tw" in lang or "hant" in lang:
            return "TC"
        return "SC"
    if lang.startswith("ko"):
        return "KR"
    return "JP"


def set_han_region(locale_name: str) -> None:
    """Pick the Noto CJK region used for Han text with no kana or Hangul."""
    global _han_region
    region = region_for_locale(locale_name or "")
    if region != _han_region:
        _han_region = region
        _runs.cache_clear()


def _text_region(text: str) -> str:
    if any(0x3040 <= ord(c) <= 0x30FF for c in text):      # hiragana, katakana
        return "JP"
    if any(0xAC00 <= ord(c) <= 0xD7A3 or 0x1100 <= ord(c) <= 0x11FF for c in text):
        return "KR"
    return _han_region


@functools.lru_cache(maxsize=64)
def _fallback_font(path: str, size: int, region: str = "") -> ImageFont.FreeTypeFont | None:
    try:
        if path.lower().endswith(".ttc") and "CJK" in os.path.basename(path):
            # The collection's order is JP, KR, SC, TC, HK; the name says which.
            wanted = f" {region}" if region else ""
            for index in range(5):
                try:
                    font = ImageFont.truetype(path, size, index=index)
                except (OSError, ValueError):
                    break
                if font.getname()[0].endswith(wanted) or not wanted:
                    return font
        return ImageFont.truetype(path, size)
    except (OSError, ValueError):
        return None


def _notdef(font: ImageFont.FreeTypeFont) -> bytes:
    return _glyph_bytes(font, "\uffff")


@functools.lru_cache(maxsize=4096)
def _glyph_bytes(font: ImageFont.FreeTypeFont, ch: str) -> bytes:
    try:
        return bytes(font.getmask(ch))
    except Exception:  # noqa: BLE001 - a font that cannot draw it has no glyph
        return b""


@functools.lru_cache(maxsize=4096)
def has_glyph(font: ImageFont.FreeTypeFont, ch: str) -> bool:
    """Whether the font really draws *ch* (as opposed to its "missing" box)."""
    if ch == "\uffff":
        return False
    return _glyph_bytes(font, ch) != _notdef(font)


def _sticky(ch: str) -> bool:
    """Characters that take the font of the one before them: spaces, joiners,
    combining marks and variation selectors have no glyph of their own to test."""
    return ch.isspace() or unicodedata.category(ch) in ("Mn", "Me", "Mc", "Cf", "Cc")


def _covers(font, text: str) -> bool:
    return all(_sticky(c) or has_glyph(font, c) for c in text)


@functools.lru_cache(maxsize=512)
def _runs(text: str, primary: ImageFont.FreeTypeFont) -> tuple[tuple[str, ImageFont.FreeTypeFont], ...]:
    """Split *text* into (piece, font) pairs.

    Almost always one pair, with the main font.  A line that needs another
    script is drawn whole in the first fallback that covers all of it (Noto CJK
    has Latin too, so mixed lines stay in one font, and right-to-left text keeps
    its shaping).  Only when no single font covers the line is it cut into runs.
    """
    if _covers(primary, text):
        return ((text, primary),)
    size = int(primary.size)
    region = _text_region(text)
    fallbacks = [f for f in (_fallback_font(p, size, region) for p in fallback_paths()) if f]
    for font in fallbacks:
        if _covers(font, text):
            return ((text, font),)
    runs: list[list] = []
    current = primary
    for ch in text:
        if not _sticky(ch):
            current = next((f for f in [primary, *fallbacks] if has_glyph(f, ch)), primary)
        if runs and runs[-1][1] is current:
            runs[-1][0] += ch
        else:
            runs.append([ch, current])
    return tuple((s, f) for s, f in runs)


def _length(draw: ImageDraw.ImageDraw, text: str, primary) -> float:
    return sum(draw.textlength(s, font=f) for s, f in _runs(text, primary))


# --------------------------------------------------------------------------
# Wrapping
# --------------------------------------------------------------------------

#: May not start a line (closing brackets, full stops, the long vowel mark…).
_NO_LINE_START = set("。、，．！？：；）」』】》〉”’)]},.!?:;%…ー")


def _breaks_anywhere(ch: str) -> bool:
    """Han, kana and fullwidth forms are written without spaces: a line may
    break between any two of them.  Korean and Thai are not in here: Hangul is
    written with spaces; Thai has no spaces but needs a dictionary to break well."""
    cp = ord(ch)
    return (0x2E80 <= cp <= 0x9FFF or 0xF900 <= cp <= 0xFAFF
            or 0xFF00 <= cp <= 0xFFEF or 0x20000 <= cp <= 0x3FFFF)


def _units(paragraph: str) -> list[tuple[str, str]]:
    """(space before, text) pieces a line may break between."""
    units: list[tuple[str, str]] = []
    space = ""
    word = ""
    for ch in paragraph:
        if ch == " ":
            if word:
                units.append((space, word))
                word, space = "", ""
            space += ch
        elif _breaks_anywhere(ch):
            if word:
                units.append((space, word))
                word, space = "", ""
            if ch in _NO_LINE_START and units:
                units[-1] = (units[-1][0], units[-1][1] + ch)
            else:
                units.append((space, ch))
                space = ""
        else:
            word += ch
    if word:
        units.append((space, word))
    return units


#: Thai vowels written *before* their consonant: a line may not end on one.
_THAI_LEADING = set("เแโใไ")


def _clusters(text: str) -> list[str]:
    """Pieces a word may be cut between: a letter keeps its combining marks
    (Thai tone marks, Indic vowel signs, accents), and a Thai leading vowel
    keeps the consonant that follows it."""
    out: list[str] = []
    glue = False
    for ch in text:
        if out and (glue or _sticky(ch)):
            out[-1] += ch
        else:
            out.append(ch)
        glue = ch in _THAI_LEADING
    return out


def _break_long(draw, text: str, font, max_width: int) -> list[str]:
    """A single word wider than the screen is cut where it has to be, never
    between a letter and its marks.  This is also how Thai, which is written
    without spaces, wraps: at the nearest letter boundary, not mid-letter."""
    pieces: list[str] = []
    line = ""
    for cluster in _clusters(text):
        if line and _length(draw, line + cluster, font) > max_width:
            pieces.append(line)
            line = cluster
        else:
            line += cluster
    pieces.append(line)
    return pieces


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
    lines: list[str] = []
    for paragraph in text.split("\n"):
        if not paragraph:
            lines.append("")
            continue
        line = ""
        for space, word in _units(paragraph):
            probe = f"{line}{space}{word}" if line else word
            if _length(draw, probe, font) <= max_width:
                line = probe
                continue
            if line:
                lines.append(line)
            if _length(draw, word, font) > max_width:
                *whole, line = _break_long(draw, word, font, max_width)
                lines.extend(whole)
            else:
                line = word
        lines.append(line)
    return lines


def is_rtl(text: str) -> bool:
    """Whether the first letter with a direction is written right to left."""
    for ch in text:
        kind = unicodedata.bidirectional(ch)
        if kind in ("R", "AL"):
            return True
        if kind == "L":
            return False
    return False


def render_text(
    text: str,
    style: TextStyle,
    max_width: int,
    *,
    align: str | None = None,
) -> Image.Image | None:
    """Render (wrapped, shadowed) text to a tight RGBA image."""
    if not text:
        return None
    font = style.font
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    lines = _wrap(probe, text, font, max_width)
    if not lines:
        return None

    used = {font} | {f for ln in lines for _, f in _runs(ln, font)}
    ascent = max(f.getmetrics()[0] for f in used)
    descent = max(f.getmetrics()[1] for f in used)
    line_h = int((ascent + descent) * style.line_spacing)
    width = max(1, int(max(_length(probe, ln, font) for ln in lines)))
    pad = int(style.shadow_radius * 3) if style.shadow else 2
    img = Image.new("RGBA", (width + pad * 2, line_h * len(lines) + pad * 2), (0, 0, 0, 0))

    justify = (align or style.justify).upper()
    alpha = int(255 * max(0.0, min(1.0, style.opacity)))

    if style.shadow:
        mask = Image.new("L", img.size, 0)
        mdraw = ImageDraw.Draw(mask)
        _draw_lines(mdraw, lines, font, width, pad, line_h, ascent, justify, 255)
        mask = mask.filter(ImageFilter.GaussianBlur(style.shadow_radius))
        shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
        shadow.putalpha(mask.point(lambda v: int(v * style.shadow_opacity)))
        img = Image.alpha_composite(img, shadow)

    draw = ImageDraw.Draw(img)
    _draw_lines(draw, lines, font, width, pad, line_h, ascent, justify,
                (*style.color, alpha))
    return img


def _draw_lines(draw, lines, font, width, pad, line_h, ascent, justify, fill) -> None:
    for i, line in enumerate(lines):
        lw = _length(draw, line, font)
        # Arabic and Hebrew start at the right: left-aligned is the default
        # setting, and it is wrong for them.  An explicit centre or right stays.
        side = "R" if justify == "L" and is_rtl(line) else justify
        if side == "C":
            x = pad + (width - lw) / 2
        elif side == "R":
            x = pad + (width - lw)
        else:
            x = pad
        baseline = pad + i * line_h + ascent
        for piece, piece_font in _runs(line, font):
            draw.text((x, baseline), piece, font=piece_font, fill=fill, anchor="ls")
            x += draw.textlength(piece, font=piece_font)


def box(size: tuple[int, int], *, opacity: float = 0.55, radius: int = 8) -> Image.Image:
    """A dark box with soft corners, to go behind a few words."""
    w, h = max(1, size[0]), max(1, size[1])
    # Drawn four times as large and shrunk: Pillow's own corners are jagged,
    # and a 4K panel at arm's length shows it.
    big = Image.new("L", (w * 4, h * 4), 0)
    ImageDraw.Draw(big).rounded_rectangle((0, 0, w * 4 - 1, h * 4 - 1), radius * 4, fill=255)
    level = max(0.0, min(1.0, opacity))
    mask = big.resize((w, h), Image.LANCZOS).point(lambda v: int(v * level))
    image = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    image.putalpha(mask)
    return image


def scrim(size: tuple[int, int], *, height_fraction: float = 0.28,
          opacity: float = 0.55, from_bottom: bool = True) -> Image.Image:
    """A soft gradient behind text so captions stay readable over bright skies."""
    import numpy as np

    w, h = size
    band = max(1, int(h * height_fraction))
    ramp = np.linspace(0.0, 1.0, band, dtype=np.float32) ** 1.8
    if from_bottom:
        column = np.concatenate([np.zeros(h - band, dtype=np.float32), ramp])
    else:
        column = np.concatenate([ramp[::-1], np.zeros(h - band, dtype=np.float32)])
    alpha = (column * opacity * 255).astype("uint8")
    arr = np.zeros((h, w, 4), dtype="uint8")
    arr[..., 3] = alpha[:, None]
    return Image.fromarray(arr, "RGBA")
