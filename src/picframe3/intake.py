"""How a picture gets onto the frame from somebody else's hands.

Mail, and soon the upload in the web page, both end the same way: some bytes
and a name that a person chose arrive, and a file has to appear in a folder of
the library, where the watcher finds it like any other new file.  Doing that
safely is the same work every time, so it lives here once:

* the folder is always **inside the first picture folder**, so a setting
  written as ``../../.ssh`` (from a typo or from somebody on the network)
  cannot make the frame write anywhere else;
* a name is made safe to write -- no folders in front, no control characters,
  no leading dot that would hide the file from the scanner;
* a file is written under a hidden ``.part`` name and renamed when it is
  whole, which the watcher sees as one finished file arriving;
* the same picture is **not saved twice**: not when it was mailed before, and
  not when it is on the frame already for any other reason, Syncthing or the
  file share included.

Nothing here needs more than the standard library and the library's own
index.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import secrets
import sqlite3
from typing import Any
from urllib.parse import quote

from .library.digest import file_digest

_log = logging.getLogger(__name__)

#: How deep a dropped folder is followed.  Four levels is an album inside a
#: year inside a trip; anything deeper is somebody's whole disk.
MAX_DEPTH = 4

#: How many files of exactly the same size are compared byte for byte (by
#: SHA-256) before the frame gives up and takes the new file as new.  Cameras
#: that write the same number of bytes for different pictures are rare; a
#: folder of a thousand empty placeholders is not a reason to read them all.
MAX_SAME_SIZE = 50


class IntakeError(Exception):
    """Something about the settings or the name, said in plain words."""


# --------------------------------------------------------------------------
# Where a file goes
# --------------------------------------------------------------------------

def picture_base(config: Any) -> str:
    """The first picture folder, with every link resolved."""
    folders = [f for f in (config.library.picture_folders or []) if str(f).strip()]
    if not folders:
        raise IntakeError("There is no picture folder to save the pictures in.")
    return os.path.realpath(os.path.expanduser(str(folders[0])))


def library_path(config: Any, path: str) -> str:
    """``path`` as the library writes it down.

    Files are saved under the first picture folder with its links resolved,
    and the scanner lists them under the folder as it is in the settings.
    With ``~/Pictures`` a link to a disk those are two names for one file, and
    looking it up, or indexing it, under the wrong one makes it two pictures.
    """
    base = picture_base(config)
    if not path.startswith(base.rstrip("/") + os.sep):
        return path
    root = os.path.abspath(os.path.expanduser(str(next(
        f for f in config.library.picture_folders if str(f).strip()))))
    return os.path.join(root, os.path.relpath(path, base))


def _inside(base: str, path: str) -> bool:
    resolved = os.path.realpath(path)
    return resolved == base or resolved.startswith(base.rstrip("/") + os.sep)


def resolve_folder(config: Any, save_to: str, what: str, example: str) -> str:
    """The folder named by a setting, inside the first picture folder.

    ``what`` and ``example`` are only for the message: "mailed pictures" and
    "Mail", "uploaded pictures" and "Upload".  An empty setting means the
    picture folder itself.
    """
    base = picture_base(config)
    wanted = str(save_to or "").replace("\\", "/").strip().strip("/")
    parts = [p for p in wanted.split("/") if p]
    if any(p in (".", "..") or p.startswith(".") for p in parts):
        raise IntakeError(f"“{save_to}” cannot be used as the folder for {what}. "
                          f"Use a plain name such as {example}.")
    path = os.path.join(base, *parts)
    if not _inside(base, path):
        raise IntakeError(f"The folder for {what} leads outside {base}.")
    return path


def subfolder(folder: str, relative: str, *, max_depth: int = MAX_DEPTH) -> str:
    """A folder below ``folder`` for a dropped directory such as ``Italy 2024/Day 1``.

    Every part is cleaned like a file name; a part that is empty after that
    (``..``, a lone dot, only control characters) is dropped, so a path can
    never climb out.  Only the first ``max_depth`` parts are kept, the rest is
    flattened into the last folder.  An empty ``relative`` is ``folder`` itself.
    """
    parts = []
    for raw in str(relative or "").replace("\\", "/").split("/"):
        part = clean_name(raw)
        if part and part not in (".", ".."):
            parts.append(part)
    parts = parts[:max_depth]
    path = os.path.join(folder, *parts) if parts else folder
    if not _inside(os.path.realpath(folder), path):
        raise IntakeError("That folder leads outside the picture folder.")
    return path


# --------------------------------------------------------------------------
# Names
# --------------------------------------------------------------------------

def clean_name(name: str) -> str:
    """A file or folder name from outside, made safe to write.

    Mail programs and browsers send names with folders in front, with control
    characters, with a leading dot that would hide the file from the scanner,
    and occasionally several hundred characters long.
    """
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if ch.isprintable() and ch not in '<>:"|?*')
    name = name.strip().lstrip(". ").strip()
    stem, ext = os.path.splitext(name)
    if len(stem) > 100:
        stem = stem[:100].rstrip()
    return (stem + ext.lower()) if stem else ""


def free_path(folder: str, basename: str) -> str:
    """``folder/basename``, or ``folder/basename-1`` and so on if it is taken."""
    destination = os.path.join(folder, basename)
    stem, ext = os.path.splitext(basename)
    n = 1
    while os.path.exists(destination):
        destination = os.path.join(folder, f"{stem}-{n}{ext}")
        n += 1
    return destination


def write(folder: str, name: str, data: bytes) -> str:
    """Write one file so that nobody ever sees half of it.

    Into a hidden name first (the scanner skips hidden files, and the
    ``.part`` ending is not a picture to it in any case), then renamed, which
    the watcher sees as one finished file arriving.
    """
    os.makedirs(folder, exist_ok=True)
    final = free_path(folder, name)
    partial = os.path.join(folder, f".{os.path.basename(final)}.part")
    try:
        with open(partial, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(partial, 0o644)
        os.replace(partial, final)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(partial)
        raise
    return final


# --------------------------------------------------------------------------
# A file that arrives in pieces
# --------------------------------------------------------------------------

class Incoming:
    """One file being received, a chunk at a time, without holding it in memory.

    A browser uploads straight to the Pi, and a video from a phone can be
    several hundred megabytes on a machine with one gigabyte.  The pieces go
    into a hidden ``.part`` file as they come, with the SHA-256 worked out on
    the way; only when the whole file is there, and has been looked at, is it
    given its real name with :meth:`commit`.  :meth:`abort` leaves nothing
    behind, and neither does a crash that is caught in time.
    """

    def __init__(self, folder: str, name: str) -> None:
        os.makedirs(folder, exist_ok=True)
        self.folder = folder
        self.name = name
        self.part = os.path.join(folder, f".{secrets.token_hex(6)}.part")
        self.size = 0
        self._hash = hashlib.sha256()
        self._fh = open(self.part, "wb")

    def add(self, chunk: bytes) -> None:
        self._fh.write(chunk)
        self._hash.update(chunk)
        self.size += len(chunk)

    @property
    def digest(self) -> str:
        return self._hash.hexdigest()

    def finish(self) -> str:
        """Close the file and make it readable; the path of the ``.part`` file."""
        self._fh.flush()
        os.fsync(self._fh.fileno())
        self._fh.close()
        os.chmod(self.part, 0o644)
        return self.part

    def commit(self) -> str:
        """Give the finished file its real name, never over another file."""
        while True:
            destination = free_path(self.folder, self.name)
            try:
                # A hard link fails if the name was taken a moment ago, which
                # a rename would silently overwrite.
                os.link(self.part, destination)
            except FileExistsError:
                continue
            except OSError:
                # No hard links on this file system (exFAT, some network
                # shares): a rename, with the small window that leaves.
                if os.path.exists(destination):
                    continue
                os.replace(self.part, destination)
                return destination
            with contextlib.suppress(OSError):
                os.unlink(self.part)
            return destination

    def abort(self) -> None:
        with contextlib.suppress(Exception):
            self._fh.close()
        with contextlib.suppress(OSError):
            os.unlink(self.part)


# --------------------------------------------------------------------------
# The same picture once
# --------------------------------------------------------------------------

def digest_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def in_library(config: Any, size: int, digest: str) -> str | None:
    """The path of a picture on the frame that is these very bytes, or ``None``.

    The library does not hash every file -- on a Pi with tens of thousands of
    pictures that would be an afternoon -- but it knows every file's size, and
    two files of different sizes cannot be the same picture.  So only the
    files of exactly this size are read and compared, which is usually none
    and rarely more than one.

    Never raises: with no index yet, or one that cannot be read, the answer is
    "not known", and the file is taken.  A duplicate is a nuisance; refusing a
    picture because a database was busy would be worse.
    """
    database = os.path.expanduser(str(getattr(config.library, "database", "") or ""))
    if not database or not os.path.exists(database):
        return None
    try:
        conn = sqlite3.connect(f"file:{quote(database)}?mode=ro", uri=True, timeout=5.0)
    except sqlite3.Error:
        return None
    try:
        rows = conn.execute("SELECT path FROM files WHERE size=? LIMIT ?",
                            (int(size), MAX_SAME_SIZE)).fetchall()
    except sqlite3.Error:
        _log.debug("library lookup failed", exc_info=True)
        return None
    finally:
        conn.close()
    for (path,) in rows:
        if not path or not os.path.isfile(path):
            continue
        if file_digest(path) == digest:
            return str(path)
    return None
