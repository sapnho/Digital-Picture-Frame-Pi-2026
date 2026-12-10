"""Photo and video metadata extraction.

Reads EXIF, IPTC and XMP through Pillow.  ``picframe`` pulled in
``exifread``, ``IPTCInfo3`` and ``defusedxml`` for the same job; Pillow already
parses all three containers and is a dependency regardless.  ``defusedxml`` is
still needed: without it ``Image.getxmp()`` warns once and returns nothing, and
every keyword, star rating and title that lives only in XMP (Lightroom,
digiKam, Windows Explorer) was silently missing.

Keywords are the union of all three places a program may have put them:
IPTC, XMP ``dc:subject`` and the ``XPKeywords`` field Windows Explorer writes
into EXIF.  A program that writes only one of them is covered, and tags
written by two programs over the years are not reduced to one program's set.

Everything returns ``None`` rather than raising: a picture frame must never
stop because one file in ten thousand has a malformed APP1 segment.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from fractions import Fraction
from typing import Any

from PIL import ExifTags, Image, IptcImagePlugin

_log = logging.getLogger(__name__)

# Big enough for any panorama a camera or a phone produces (a 120 MP image is
# 30 m of 4K screen), small enough that a decompression bomb dropped into the
# guest share cannot claim 1.5 GB on a Pi and take the frame down with it.
Image.MAX_IMAGE_PIXELS = 120_000_000

IMAGE_EXTENSIONS = {
    ".jpg", ".jpeg", ".jpe", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff",
    ".heic", ".heif", ".avif", ".jfif",
}
VIDEO_EXTENSIONS = {".mp4", ".m4v", ".mov", ".mkv", ".avi", ".webm", ".mpg", ".mpeg", ".3gp"}

_EXIF_TAGS = {v: k for k, v in ExifTags.TAGS.items()}
_GPS_TAGS = {v: k for k, v in ExifTags.GPSTAGS.items()}

# IPTC record/dataset pairs we care about
_IPTC_TITLE = (2, 5)
_IPTC_CAPTION = (2, 120)
_IPTC_KEYWORDS = (2, 25)
_IPTC_CITY = (2, 90)
_IPTC_COUNTRY = (2, 101)

# Windows Explorer's "Tags" field: UTF-16LE, semicolon separated, in IFD0.
_EXIF_XP_KEYWORDS = 0x9C9E

#: Bumped whenever this module starts finding something in a file it did not
#: find before.  The library re-reads every picture indexed by an older
#: revision once, because a scan otherwise only reads files whose bytes have
#: changed.  1: XMP readable at all (defusedxml), every keyword of a list,
#: Windows XPKeywords, keywords merged across IPTC, XMP and EXIF.
METADATA_REV = 1


@dataclass
class PhotoMeta:
    path: str
    width: int = 0
    height: int = 0
    orientation: int = 1
    taken_at: float | None = None        # POSIX timestamp, local wall clock
    make: str | None = None
    model: str | None = None
    lens: str | None = None
    f_number: float | None = None
    exposure_time: str | None = None
    iso: int | None = None
    focal_length: float | None = None
    latitude: float | None = None
    longitude: float | None = None
    title: str | None = None
    caption: str | None = None
    tags: list[str] = field(default_factory=list)
    rating: int | None = None
    is_video: bool = False
    duration: float | None = None

    @property
    def is_portrait(self) -> bool:
        w, h = self.display_size
        return h > w

    @property
    def display_size(self) -> tuple[int, int]:
        """Size after the EXIF orientation has been applied."""
        if self.orientation in (5, 6, 7, 8):
            return self.height, self.width
        return self.width, self.height

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bytes):
        for enc in ("utf-8", "latin-1"):
            try:
                value = value.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:  # pragma: no cover
            return None
    text = str(value).replace("\x00", "").strip()
    return text or None


def _add_tags(meta: PhotoMeta, values: Any) -> None:
    """Merge keywords into ``meta.tags``, keeping what earlier containers gave."""
    if values is None:
        return
    if not isinstance(values, (list, tuple)):
        values = [values]
    new = {t for t in (_clean(v) for v in values) if t}
    if new:
        meta.tags = sorted(set(meta.tags) | new)


def _decode_xp(value: Any) -> str | None:
    """Text of a Windows ``XP*`` EXIF field (UTF-16LE bytes, NUL-terminated)."""
    if isinstance(value, (tuple, list)):
        try:
            value = bytes(value)
        except (TypeError, ValueError):
            return None
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-16-le", errors="ignore")
    if not isinstance(value, str):
        return None
    return value.replace("\x00", "").strip() or None


def _to_float(value: Any) -> float | None:
    try:
        if isinstance(value, (tuple, list)) and len(value) == 2:
            return float(value[0]) / float(value[1]) if value[1] else None
        return float(value)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _parse_exif_datetime(text: Any, offset: Any = None) -> float | None:
    text = _clean(text)
    if not text:
        return None
    text = text.replace("/", ":").replace("-", ":", 2)
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y:%m:%d %H:%M", "%Y:%m:%d"):
        try:
            dt = datetime.strptime(text[: len(fmt) + 4], fmt)
        except ValueError:
            continue
        tz = _parse_offset(offset)
        if tz is not None:
            dt = dt.replace(tzinfo=tz)
        return dt.timestamp()
    return None


def _parse_offset(offset: Any):
    text = _clean(offset)
    if not text:
        return None
    m = re.fullmatch(r"([+-])(\d{2}):?(\d{2})", text)
    if not m:
        return None
    from datetime import timedelta

    sign = 1 if m.group(1) == "+" else -1
    return timezone(sign * timedelta(hours=int(m.group(2)), minutes=int(m.group(3))))


def _gps_to_degrees(value, ref) -> float | None:
    try:
        d, m, s = (float(x) for x in value)
    except (TypeError, ValueError):
        return None
    deg = d + m / 60.0 + s / 3600.0
    if _clean(ref) in ("S", "W"):
        deg = -deg
    return round(deg, 7)


def _format_exposure(value) -> str | None:
    f = _to_float(value)
    if f is None:
        return None
    if f >= 1:
        return f"{f:g}s"
    frac = Fraction(f).limit_denominator(8000)
    return f"1/{round(1 / f)}s" if frac.numerator == 1 or f < 1 else f"{frac}s"


def read(path: str, *, load_iptc: bool = True, load_xmp: bool = True) -> PhotoMeta | None:
    """Extract metadata without decoding the full image.

    Returns ``None`` only when the file cannot be opened as an image at all --
    it is missing, or the plugin for its format is not installed.  Anything
    that goes wrong after that is per-container and costs only what that
    container held: a malformed APP1 segment used to discard the size, the
    date, the tags and the caption together and make the whole file
    unindexable, so it was read again, and failed again, on every single scan.
    """
    return read_with_reason(path, load_iptc=load_iptc, load_xmp=load_xmp)[0]


def read_with_reason(path: str, *, load_iptc: bool = True,
                     load_xmp: bool = True) -> tuple[PhotoMeta | None, str | None]:
    """:func:`read`, plus a plain sentence saying why a file could not be read.

    ``picframe3 scan`` used to report "47 files could not be read" and nothing
    else; the reason went to the debug log, which the scan command did not
    even honour.  The sentence names what the file really is where its first
    bytes tell (a HEIC or a web page saved under a .jpg name, an interrupted
    copy), because that is what the owner needs to put it right.
    """
    ext = os.path.splitext(path)[1].lower()
    if ext in VIDEO_EXTENSIONS:
        return _read_video(path), None
    meta = PhotoMeta(path=path, is_video=False)
    try:
        with Image.open(path) as img:
            meta.width, meta.height = img.size
            for stage, reader in (("EXIF", _read_exif),
                                  ("IPTC", _read_iptc if load_iptc else None),
                                  ("XMP", _read_xmp if load_xmp else None)):
                if reader is None:
                    continue
                try:
                    reader(img, meta)
                except Exception as exc:
                    # Absent, not fatal: what the other containers gave is
                    # still worth indexing.
                    _log.debug("%s unreadable in %s: %s", stage, path, exc)
    except Exception as exc:
        why = why_unreadable(path, exc)
        _log.debug("metadata read failed for %s: %s (%s)", path, why, exc)
        return None, why
    if meta.taken_at is None:
        try:
            meta.taken_at = os.path.getmtime(path)
        except OSError:
            pass
    return meta, None


def _heif_installed() -> bool:
    try:
        import pillow_heif  # type: ignore # noqa: F401
    except ImportError:
        return False
    return True


def why_unreadable(path: str, exc: BaseException) -> str:
    """Say in one plain sentence why Pillow could not open *path*."""
    if isinstance(exc, PermissionError):
        return ("no permission to read it; give the file to the frame's user "
                "(sudo chown) or make it readable (chmod a+r)")
    if isinstance(exc, FileNotFoundError):
        return "it was gone by the time it was read"
    if isinstance(exc, Image.DecompressionBombError):
        return (f"too large for the frame (more than "
                f"{2 * (Image.MAX_IMAGE_PIXELS or 0) // 1_000_000} megapixels)")
    try:
        with open(path, "rb") as fh:
            head = fh.read(64)
    except OSError as err:
        return f"the file cannot be opened: {err.strerror or err}"
    if not isinstance(exc, Image.UnidentifiedImageError):
        detail = str(exc).replace(path, "").strip(" :'") or type(exc).__name__
        kind = "JPEG" if head.startswith(b"\xff\xd8") else "picture"
        return f"the {kind} is damaged or cut short ({detail})"
    return _what_it_is(head)


#: ISO base media "brands" (bytes 8..12) of the still-picture formats.
_HEIF_BRANDS = {b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1"}


def _what_it_is(head: bytes) -> str:
    """Name the format a file's first bytes give away, as advice."""
    return _identify(head)[0]


def _identify(head: bytes) -> tuple[str, bool]:
    """The sentence for :func:`_what_it_is`, and whether the file is broken.

    Broken means no program could make a picture of it: only zero bytes, a
    JPEG that falls apart after its first bytes, or bytes that are no format
    at all.  A HEIC, a video or a PDF is a good file of another kind, and
    ``picframe3 scan --move-unreadable`` must leave it where it is.
    """
    if not head.strip(b"\x00"):
        return ("the file is empty inside (only zero bytes), so the copy was "
                "probably interrupted; copy it again"), True
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"avif", b"avis"):
            return "it is an AVIF picture, which this frame cannot open", False
        if brand in _HEIF_BRANDS:
            if _heif_installed():
                return "it is a HEIC picture that could not be decoded (damaged)", False
            return ("it is a HEIC picture (iPhone format) and HEIC support is "
                    "not installed; picframe3 doctor says how to add it"), False
        return "it is a video or other MP4-style file, not a picture", False
    if head.startswith(b"\xff\xd8"):
        return "it starts like a JPEG but is damaged", True
    if head.startswith(b"\xff\x0a") or head[4:12] == b"JXL \r\n\x87\n":
        return "it is a JPEG XL picture, which this frame cannot open", False
    low = head.lstrip().lower()
    if low.startswith((b"<!doctype", b"<html", b"<?xml", b"<head", b"<svg")):
        return "it is a web page or text file saved with a picture's name", False
    if head.startswith(b"%PDF"):
        return "it is a PDF document, not a picture", False
    if head.startswith(b"PK\x03\x04"):
        return "it is a ZIP archive (or an Office file), not a picture", False
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return ("it is a TIFF or camera RAW file in a form this frame cannot "
                "open; save it as JPEG"), False
    if head.startswith(b"8BPS"):
        return "it is a Photoshop file in a form this frame cannot open", False
    return ("not a picture format the frame knows; it begins with "
            + " ".join(f"{b:02x}" for b in head[:8])), True


def damaged_reason(path: str) -> str | None:
    """Say why *path* is broken beyond use, or ``None`` if it is not.

    Looked at afresh rather than taken from a scan, because this decides
    whether a file is moved out of the picture folders: a file that has been
    copied again since the scan, or that opens now, stays.  Only files no
    program could show count (see :func:`_identify`).  Everything else the
    frame cannot read -- a HEIC without pillow-heif, a file it may not read,
    a picture over the pixel limit, a share that hiccuped -- is a good file
    that wants something fixed, and moving it would hide a photograph.
    """
    if os.path.splitext(path)[1].lower() in VIDEO_EXTENSIONS:
        return None
    try:
        with Image.open(path):
            return None
    except Image.DecompressionBombError:
        return None
    except Image.UnidentifiedImageError:
        try:
            with open(path, "rb") as fh:
                head = fh.read(64)
        except OSError:
            return None
        why, broken = _identify(head)
        return why if broken else None
    except OSError as exc:
        if exc.errno is not None:
            # Permission, a file that went, an I/O error on a share: the
            # system's trouble, not the file's.  Pillow's own "truncated" and
            # "cannot identify" errors carry no errno.
            return None
        return why_unreadable(path, exc)
    except Exception as exc:
        # Pillow knew the format and could not open it: damaged.
        return why_unreadable(path, exc)


def _read_exif(img: Image.Image, meta: PhotoMeta) -> None:
    try:
        exif = img.getexif()
    except Exception:
        return
    if not exif:
        return
    meta.orientation = int(exif.get(_EXIF_TAGS.get("Orientation", 274), 1) or 1)
    meta.make = _clean(exif.get(_EXIF_TAGS.get("Make", 271)))
    meta.model = _clean(exif.get(_EXIF_TAGS.get("Model", 272)))
    meta.title = meta.title or _clean(exif.get(_EXIF_TAGS.get("ImageDescription", 270)))
    xp_keywords = _decode_xp(exif.get(_EXIF_XP_KEYWORDS))
    if xp_keywords:
        _add_tags(meta, xp_keywords.split(";"))
    try:
        ifd = exif.get_ifd(0x8769)
    except Exception:
        ifd = {}
    meta.taken_at = (
        _parse_exif_datetime(ifd.get(36867), ifd.get(36881))
        or _parse_exif_datetime(ifd.get(36868), ifd.get(36882))
        or _parse_exif_datetime(exif.get(306), ifd.get(36880))
    )
    meta.f_number = _to_float(ifd.get(33437))
    meta.exposure_time = _format_exposure(ifd.get(33434))
    iso = ifd.get(34855) or ifd.get(34867)
    if isinstance(iso, (tuple, list)) and iso:
        iso = iso[0]
    try:
        meta.iso = int(iso) if iso is not None else None
    except (TypeError, ValueError):
        meta.iso = None
    meta.focal_length = _to_float(ifd.get(37386))
    meta.lens = _clean(ifd.get(42036)) or _clean(ifd.get(0xA434))
    try:
        gps = exif.get_ifd(0x8825)
    except Exception:
        gps = {}
    if gps:
        meta.latitude = _gps_to_degrees(gps.get(_GPS_TAGS.get("GPSLatitude", 2)),
                                        gps.get(_GPS_TAGS.get("GPSLatitudeRef", 1)))
        meta.longitude = _gps_to_degrees(gps.get(_GPS_TAGS.get("GPSLongitude", 4)),
                                         gps.get(_GPS_TAGS.get("GPSLongitudeRef", 3)))


def _read_iptc(img: Image.Image, meta: PhotoMeta) -> None:
    try:
        info = IptcImagePlugin.getiptcinfo(img)
    except Exception:
        return
    if not info:
        return
    meta.title = _clean(info.get(_IPTC_TITLE)) or meta.title
    meta.caption = _clean(info.get(_IPTC_CAPTION)) or meta.caption
    _add_tags(meta, info.get(_IPTC_KEYWORDS))


def _read_xmp(img: Image.Image, meta: PhotoMeta) -> None:
    try:
        xmp = img.getxmp()
    except Exception:
        return
    if not xmp:
        return
    # Pillow drops the namespace prefixes, so dc:subject arrives as
    # "xmpmeta.RDF.Description.subject.Bag.li" with the keywords as a list.
    # Every value is kept: a Bag of five keywords is five leaves under one
    # key, and keeping only the first is what lost all but one tag.
    flat: dict[str, list[Any]] = {}

    def walk(node, prefix=""):
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, f"{prefix}.{k}" if prefix else k)
        elif isinstance(node, list):
            for v in node:
                walk(v, prefix)
        else:
            flat.setdefault(prefix, []).append(node)

    walk(xmp)
    for key, values in flat.items():
        parts = key.lower().split(".")
        if parts[-1] == "rating" and meta.rating is None:
            # xmp:Rating is 0..5 (-1 = rejected).  MicrosoftPhoto:Rating, which
            # Windows writes next to it under the same bare name, is a
            # percentage; it is skipped by its range.
            for value in values:
                try:
                    stars = int(float(value))
                except (TypeError, ValueError):
                    continue
                if 0 <= stars <= 5:
                    meta.rating = stars
                    break
        elif "subject" in parts:
            # dc:subject only.  lr:hierarchicalSubject ("Places|Italy|Rome")
            # repeats the same keywords as paths, and MicrosoftPhoto's
            # LastKeywordXMP repeats them as they were before the last edit.
            _add_tags(meta, values)
        elif parts[-1] in ("li", "text") and len(parts) >= 3:
            # dc:title / dc:description: rdf:Alt of language variants; a
            # variant with an xml:lang attribute arrives as {"lang", "text"}.
            field_name = parts[-3] if parts[-1] == "li" else parts[-4]
            if field_name == "title" and meta.title is None:
                meta.title = _clean(values[0])
            elif field_name == "description" and meta.caption is None:
                meta.caption = _clean(values[0])


def _read_video(path: str) -> PhotoMeta | None:
    """Probe a video's dimensions, rotation and duration via GStreamer."""
    meta = PhotoMeta(path=path, is_video=True)
    try:
        from .video import probe

        info = probe(path)
        if info:
            meta.width = info.get("width", 0)
            meta.height = info.get("height", 0)
            meta.duration = info.get("duration")
            meta.orientation = info.get("orientation", 1)
            meta.taken_at = info.get("taken_at")
    except Exception as exc:
        _log.debug("video probe failed for %s: %s", path, exc)
    if meta.taken_at is None:
        try:
            meta.taken_at = os.path.getmtime(path)
        except OSError:
            pass
    return meta


def is_supported(path: str) -> bool:
    ext = os.path.splitext(path)[1].lower()
    return ext in IMAGE_EXTENSIONS or ext in VIDEO_EXTENSIONS


def is_video(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in VIDEO_EXTENSIONS
