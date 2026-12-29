"""Pictures from a USB stick, plugged in and pulled out while the frame runs.

Raspberry Pi OS Lite mounts nothing by itself, so for a long time the only way
to show a stick was a line in /etc/fstab, written by hand (issue #4).  Two
halves now do it:

* **the Pi** mounts the stick.  ``packaging/70-picframe3-usb.rules`` is a udev
  rule that hands every exFAT or FAT32 stick to ``systemd-mount`` at
  :data:`MOUNT_POINT`, owned by the frame's user, and systemd takes the mount
  away again when the stick is pulled out.  It is installed by setup, with the
  other system files, whatever the setting says: a mounted stick that nobody
  plays is harmless, and switching the setting on then needs no sudo.
* **the frame** (``library.usb_stick``) adds the mount point to the picture
  folders, looks every few seconds whether a stick is in, and while one is,
  shows only the pictures on it.  Pulled out, the slideshow goes back to the
  usual folders.

This module is the part of the second half that needs no frame: where the
stick is, which folders get scanned, and which pictures are in the running.
"""

from __future__ import annotations

import os
from collections.abc import Sequence

#: Where the udev rule mounts a stick.  The same folder the manual fstab line
#: in the answer to issue #4 used, so a frame set up that way already has it
#: among its picture folders.
MOUNT_POINT = "/media/usb"

#: The folder a backup lives in on the stick (:mod:`picframe3.backup`).  Its
#: pictures are copies of the frame's own, so the scanner never goes in there.
BACKUP_FOLDER = "picframe3-backup"


def _norm(path: str) -> str:
    return os.path.abspath(os.path.expanduser(path)).rstrip("/") or "/"


def stick_present(mount_point: str = MOUNT_POINT) -> bool:
    """Whether a stick is mounted there, not merely whether the folder exists.

    systemd creates the folder and leaves it behind when the stick goes, so an
    empty ``/media/usb`` is the usual state of a frame without a stick.
    """
    try:
        return os.path.ismount(mount_point)
    except OSError:
        return False


def scan_roots(folders: Sequence[str], enabled: bool,
               mount_point: str = MOUNT_POINT) -> list[str]:
    """The picture folders, with the stick's added when the setting is on.

    Added only once: a frame that already lists ``/media/usb`` by hand (the
    fstab way) keeps a single entry.
    """
    roots = [str(f) for f in folders if str(f).strip()]
    if enabled and _norm(mount_point) not in {_norm(r) for r in roots}:
        roots.append(mount_point)
    return roots


def scope(enabled: bool, present: bool, stick_has_pictures: bool,
          mount_point: str = MOUNT_POINT) -> tuple[str, tuple[str, ...]]:
    """Which part of the index the slideshow may play: ``(only_under, leave_out)``.

    * setting off: everything, as before -- a stick listed by hand among the
      picture folders is just another folder;
    * a stick is in and has pictures: only the stick;
    * otherwise: everything except the stick, so a picture from a stick that
      has just been pulled out is never picked and then found missing.  Its
      rows stay in the index (a missing folder is not a deletion), ready for
      when the same stick comes back.

    A stick with no pictures on it leaves the slideshow as it is rather than
    turning the screen to "No pictures yet".
    """
    if not enabled:
        return "", ()
    where = _norm(mount_point)
    if present and stick_has_pictures:
        return where, ()
    return "", (where,)


def is_under(path: str, folder: str) -> bool:
    """Whether ``path`` is inside ``folder`` (the folder itself does not count)."""
    return bool(folder) and path.startswith(folder.rstrip("/") + "/")
