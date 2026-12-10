"""Moving broken files out of the picture folders (``picframe3 scan --move-unreadable``).

Issue #23: once the scan said *why* files could not be read, the next question
was how to get rid of the broken ones without hunting for each by hand.

They are not deleted.  They go the way a picture removed on the web page goes:
into ``library.deleted_folder``, with a line in the removal journal, so they
show up on the Removed tab, where "Put it back" and "Delete for good" already
work.  Nothing leaves the library without a record, and only the web page
deletes for good.

Only files that are broken beyond use are moved (see
:func:`picframe3.media.metadata.damaged_reason`).  A HEIC without pillow-heif,
a file the frame may not read, a picture over the pixel limit: those are good
photographs that want something fixed, and they stay where they are.
"""

from __future__ import annotations

import logging
import os
import shutil
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from types import SimpleNamespace

from ..media import metadata
from .digest import file_digest
from .removed import RemovalLog, free_path

_log = logging.getLogger(__name__)

#: A file changed this recently may still be arriving -- a copy over Samba
#: writes the bytes over minutes -- and half a JPEG looks exactly like a broken
#: one.  It is left for the next scan.
MIN_AGE_SECONDS = 600

#: The journal's ``source`` for these removals; the Removed tab names it.
SOURCE = "scan"


@dataclass
class Cleanup:
    #: ``(path, reason)`` for every file found broken, moved or not.
    damaged: list[tuple[str, str]] = field(default_factory=list)
    #: original path -> where it now is.
    moved: dict[str, str] = field(default_factory=dict)
    #: original path -> why it could not be moved.
    failed: dict[str, str] = field(default_factory=dict)
    #: Broken, but changed in the last few minutes, so perhaps still copying.
    too_new: list[str] = field(default_factory=list)


def find_damaged(paths: Iterable[str], *, now: float | None = None,
                 min_age: float = MIN_AGE_SECONDS) -> Cleanup:
    """Look at each path afresh and sort out the broken ones."""
    now = time.time() if now is None else now
    out = Cleanup()
    for path in paths:
        why = metadata.damaged_reason(path)
        if why is None:
            continue
        try:
            mtime = os.stat(path).st_mtime
        except OSError:
            continue
        if now - mtime < min_age:
            out.too_new.append(path)
            continue
        out.damaged.append((path, why))
    return out


def _file_only(path: str, size: int) -> SimpleNamespace:
    """What the journal needs about a file the index never held."""
    return SimpleNamespace(
        path=path, folder=os.path.dirname(path), basename=os.path.basename(path),
        size=size, is_video=False, width=None, height=None, taken_at=None,
        title=None, caption=None, location=None, latitude=None, longitude=None,
        tags=[], make=None, model=None, rating=None, duration=None,
        play_count=0, last_played=None,
    )


def move_damaged(paths: Iterable[str], library, deleted_folder: str, *,
                 now: float | None = None,
                 min_age: float = MIN_AGE_SECONDS) -> Cleanup:
    """Move the broken files among *paths* into *deleted_folder*.

    The journal line is written once the file has moved and before its index
    row (if it ever had one) is dropped, the same order the frame keeps when a
    picture is removed on the web page.
    """
    out = find_damaged(paths, now=now, min_age=min_age)
    if not out.damaged:
        return out
    folder = os.path.expanduser(deleted_folder)
    os.makedirs(folder, exist_ok=True)
    journal = RemovalLog(folder)
    for path, why in out.damaged:
        try:
            size = os.stat(path).st_size
            destination = free_path(folder, os.path.basename(path))
            shutil.move(path, destination)
        except OSError as exc:
            out.failed[path] = exc.strerror or str(exc)
            _log.warning("cannot move %s aside: %s", path, exc)
            continue
        record = library.by_path(path) or _file_only(path, size)
        journal.record(record, os.path.basename(destination), source=SOURCE,
                       digest=file_digest(destination) or "", reason=why)
        library.forget([path])
        out.moved[path] = destination
        _log.info("moved broken %s to %s (%s)", path, destination, why)
    return out
