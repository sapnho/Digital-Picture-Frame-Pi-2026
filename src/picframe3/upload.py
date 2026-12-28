"""Pictures dropped onto the web page.

The page can hand the frame a file the same way a mailbox does: a person who
has a photograph, and a browser, and no Syncthing.  Each file arrives in a
request of its own -- ``PUT /api/upload?name=beach.jpg&folder=Italy%202024``
with the file as the body -- so that the page can show progress for each, carry
on with the next when one is refused, and so that the frame never has to hold
more than a chunk of it in memory.  There is no multipart encoding to take
apart, and so no extra package for it either.

What happens to a file is what happens to a mailed one, and is done by
:mod:`picframe3.intake`: it goes into a folder inside the first picture
folder, under a name that is safe to write, and a picture that is on the frame
already is not saved a second time.  What is specific to an upload is here:

* **It is off until switched on** (``upload.enabled``), because this is the one
  place where the network writes files onto the frame, and the web interface
  has no password unless the owner sets one.
* **The size limit is the setting's**, and only for this one path.  Everything
  else the interface accepts is held to one megabyte, and that stays so.
* **Only pictures and videos** -- by the ending of the name, and for a picture
  by looking at the file once it is here.  A web page saved as ``a.jpg`` is
  refused, with the reason.
* **The disk is not filled up.**  A file that would leave less than a quarter
  of a gigabyte is refused before it is read.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
from collections.abc import AsyncIterator
from typing import Any

from . import intake
from .media.metadata import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS, read_with_reason

_log = logging.getLogger(__name__)

MB = 1024 * 1024

#: What the disk must have left after the file is written.
MIN_FREE_BYTES = 256 * MB

#: How long a file may stop arriving before it is given up.
STALL_SECONDS = 60.0

#: How many uploaded files a running frame remembers by content.  The library
#: only knows a file once the scanner has been to see it, which for a folder of
#: two hundred pictures dropped at once is after the last of them has arrived.
KEEP_RECENT = 5000

#: Formats Pillow can only open with a plug-in the frame may not have.  They
#: are kept without looking, as mailed ones are: the scanner decides, and says
#: why when it cannot.
UNCHECKED = {".heic", ".heif", ".avif"}


class UploadError(Exception):
    """A refusal, with the HTTP status that goes with it and a plain reason."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def limit_bytes(config: Any) -> int:
    """The largest body ``/api/upload`` takes, from the setting."""
    try:
        megabytes = int(config.upload.max_file_mb)
    except (TypeError, ValueError):
        megabytes = 500
    return max(1, megabytes) * MB


def status(config: Any) -> dict[str, Any]:
    """What the page needs to know before it offers to take files."""
    cfg = config.upload
    try:
        folder = intake.resolve_folder(config, cfg.save_to, "uploaded pictures", "Upload")
        base = intake.picture_base(config)
        shown = os.path.relpath(folder, base)
        error = ""
    except intake.IntakeError as exc:
        shown, error = "", str(exc)
    return {
        "enabled": bool(cfg.enabled),
        "folder": "" if shown == "." else shown,
        "max_file_mb": limit_bytes(config) // MB,
        "videos": bool(config.library.include_videos),
        "extensions": sorted(IMAGE_EXTENSIONS | (VIDEO_EXTENSIONS if config.library.include_videos
                                                 else set())),
        "error": error,
    }


def _destination(config: Any, name: str, folder: str,
                 guest: bool = False) -> tuple[str, str]:
    """(folder to write in, clean file name), or an :class:`UploadError`."""
    cfg = config.upload
    # The guests' page has a switch of its own, and its caller has looked at it.
    if not (cfg.enabled or guest):
        raise UploadError(403, "Uploading from the web page is switched off. "
                               "Switch it on under Settings, Upload from the browser.")
    clean = intake.clean_name(name)
    ext = os.path.splitext(clean)[1].lower()
    if not clean or ext not in IMAGE_EXTENSIONS | VIDEO_EXTENSIONS:
        raise UploadError(415, f"{name or 'This file'} is not a picture or a video "
                               f"the frame can show.")
    if ext in VIDEO_EXTENSIONS and not config.library.include_videos:
        raise UploadError(415, f"{clean} is a video, and videos are switched off "
                               f"in the library settings.")
    try:
        base = intake.resolve_folder(config, cfg.save_to, "uploaded pictures", "Upload")
        return intake.subfolder(base, folder), clean
    except intake.IntakeError as exc:
        raise UploadError(409, str(exc)) from None


def _free_space(folder: str) -> int:
    probe = os.path.abspath(folder)
    while not os.path.exists(probe) and os.path.dirname(probe) != probe:
        probe = os.path.dirname(probe)
    return shutil.disk_usage(probe).free


def _length(request: Any) -> int:
    raw = request.headers.get("content-length", "")
    if not raw.isdigit():
        raise UploadError(411, "The upload needs a Content-Length.")
    return int(raw)


def _look(part: str, clean: str) -> None:
    """Refuse a picture that is not one.  Runs on a thread."""
    ext = os.path.splitext(clean)[1].lower()
    if ext in VIDEO_EXTENSIONS or ext in UNCHECKED:
        return
    meta, reason = read_with_reason(part)
    if meta is None:
        raise UploadError(415, f"{clean} cannot be used: {reason or 'it is not a picture'}.")


async def _chunks(request: Any, clean: str) -> AsyncIterator[bytes]:
    """The body, piece by piece, for as long as pieces keep coming.

    A phone that is carried out of the Wi-Fi says nothing, and the connection
    then stays open for hours -- with one of the two upload places taken.
    """
    stream = request.stream().__aiter__()
    while True:
        try:
            chunk = await asyncio.wait_for(anext(stream), STALL_SECONDS)
        except StopAsyncIteration:
            return
        except TimeoutError:
            raise UploadError(408, f"{clean} stopped arriving.") from None
        yield chunk


async def receive(frame: Any, request: Any, name: str, folder: str = "",
                  recent: dict[str, str] | None = None) -> dict[str, Any]:
    """:func:`take`, for a page that only wants to know how it went."""
    return (await take(frame, request, name, folder, recent))[0]


async def take(frame: Any, request: Any, name: str, folder: str = "",
               recent: dict[str, str] | None = None, *,
               guest: bool = False) -> tuple[dict[str, Any], str]:
    """Take one file from ``request`` and put it on the frame.

    ``recent`` maps the SHA-256 of what this process has saved to where it
    went, so that the same picture twice in one drop is saved once, before the
    scanner has found the first.  ``guest`` says it comes from the guests'
    page, which has its own switch.  Returns what the page shows for it, and
    where the picture is -- the one that was there already, for a duplicate.
    Raises :class:`UploadError` for anything that is the sender's to put right.
    """
    config = frame.config
    destination, clean = _destination(config, name, folder, guest)
    length = _length(request)
    limit = limit_bytes(config)
    if length <= 0:
        raise UploadError(400, f"{clean} is empty.")
    if length > limit:
        raise UploadError(413, f"{clean} is {length // MB} MB, and the frame takes "
                               f"files up to {limit // MB} MB.")
    loop = asyncio.get_running_loop()
    if await loop.run_in_executor(None, _free_space, destination) - length < MIN_FREE_BYTES:
        raise UploadError(507, f"There is not enough room left on the frame for {clean}.")

    incoming = await loop.run_in_executor(None, intake.Incoming, destination, clean)
    try:
        async for chunk in _chunks(request, clean):
            if incoming.size + len(chunk) > limit:
                raise UploadError(413, f"{clean} is larger than the frame takes "
                                       f"({limit // MB} MB).")
            await loop.run_in_executor(None, incoming.add, chunk)
        if incoming.size == 0:
            raise UploadError(400, f"{clean} is empty.")
        part = await loop.run_in_executor(None, incoming.finish)
        await loop.run_in_executor(None, _look, part, clean)
        known = (recent or {}).get(incoming.digest)
        if known and not os.path.exists(known):
            known = None                 # taken away again since; take it afresh
        if not known:
            known = await loop.run_in_executor(
                None, intake.in_library, config, incoming.size, incoming.digest)
        base = intake.picture_base(config)
        if known:
            incoming.abort()
            return {"status": "duplicate", "name": clean, "size": incoming.size,
                    "same_as": os.path.relpath(known, base)}, known
        saved = await loop.run_in_executor(None, incoming.commit)
    except BaseException:
        incoming.abort()
        raise
    if recent is not None:
        recent[incoming.digest] = saved
        while len(recent) > KEEP_RECENT:
            del recent[next(iter(recent))]
    _log.info("uploaded %s (%d bytes)", os.path.relpath(saved, base), incoming.size)
    arrived = getattr(frame, "upload_arrived", None)
    if arrived is not None:
        with contextlib.suppress(Exception):
            arrived([saved])
    shown = os.path.relpath(os.path.dirname(saved), base)
    return {"status": "saved", "name": os.path.basename(saved), "size": incoming.size,
            "folder": "" if shown == "." else shown}, saved
