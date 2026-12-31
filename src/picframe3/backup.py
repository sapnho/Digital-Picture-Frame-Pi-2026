"""A backup of the frame on a USB stick, and the way back from it (issue #43).

A Raspberry Pi keeps everything on one SD card, and SD cards die.  The system
and picframe3 can be installed again at any time; what cannot is what makes
the frame *this* frame.  So that is what is backed up, and only that:

* **the pictures**, as ordinary files in ordinary folders, so any computer can
  open them, and only the new ones are copied each time.  Photographs that
  came by mail, from a guest or from the settings page exist nowhere else;
* **the settings and what the frame has learned**, as one small zip per day:
  the configuration with its passwords, the index with the AI tags, the
  held-out pictures and the play history, and the journal of removed pictures.

On the stick it looks like this::

    picframe3-backup/
        Pictures/                 the picture folder, as it is on the frame
        Settings/
            frame-2026-12-29.zip  the last seven days there was a backup
        backup.json               whose backup this is, and when it last ran
        README.txt

Some rules the rest follows from:

* **A stick is asked about once.**  The frame never writes to one it has not
  been told to use: it may be a guest's.  ``backup.json`` is what "told to"
  looks like, and it carries the id of the frame it belongs to.
* **Nothing is deleted from the stick** except settings older than the last
  seven.  A picture removed on the frame stays on the stick, but it is not in
  the list the zip carries, so a restore does not bring it back.
* **The stick can go at any moment.**  Every file is written under a temporary
  name, flushed, and only then renamed, and the stick is looked for again
  before each one: once it is out, ``/media/usb`` is a folder on the card.
* **A restore never overwrites a picture**, and swaps the settings and the
  index in at the next start (:func:`finish_pending`), because the running
  frame has both open.

File names are the awkward part.  FAT and exFAT refuse ``: ? " * < > |`` and do
not tell ``IMG.jpg`` from ``img.JPG``, so the name on the stick can differ from
the name on the frame.  The zip lists both.
"""

from __future__ import annotations

import contextlib
import errno
import json
import logging
import os
import re
import shutil
import socket
import sqlite3
import tempfile
import threading
import time
import uuid
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from . import __version__, screens
from .config import Config
from .library.db import SCHEMA_VERSION
from .library.removed import JOURNAL_NAME
from .usb import BACKUP_FOLDER, MOUNT_POINT, stick_present

_log = logging.getLogger(__name__)

#: The layout described above.  A stick with a higher number was written by a
#: newer picframe3, and is left alone rather than half understood.
FORMAT = 1

MARKER = "backup.json"
SETTINGS_FOLDER = "Settings"
PART_NAME = ".picframe3-part"
KEEP_DAYS = 7

#: A backup is due when the last one is older than this.  Less than a day, so
#: that a frame which is on from eight to ten gets one every day instead of
#: slipping a little later each time.
DUE_AFTER = 20 * 3600.0
#: After an attempt that failed with the stick still in.
RETRY_AFTER = 3600.0
#: How long after the frame has started the first backup may begin.
SETTLE_SECONDS = 120.0
#: No backup for this long is worth a warning on the page.
STALE_AFTER = 35 * 86400.0

#: FAT32 cannot hold a larger file.
FAT_MAX_FILE = 4 * 1024 ** 3 - 1
#: Left free on the stick and on the card, for directories and the zips.
SPARE = 64 * 1024 * 1024

CHUNK = 1024 * 1024

#: Where a restore leaves the settings and the index until the next start.
PENDING_DIR = "~/.local/share/picframe3/restore"
PENDING_PLAN = "plan.json"

STATE_FRAME = "backup_frame"
STATE_LAST = "backup_last"

_ZIP_NAME = re.compile(r"^frame-(\d{4}-\d{2}-\d{2})\.zip$")
_FORBIDDEN = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_RESERVED = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)(\.|$)", re.IGNORECASE)
_NETWORK = ("nfs", "cifs", "smb", "9p", "afs", "ceph", "davfs", "fuse.sshfs",
            "fuse.rclone", "fuse.davfs", "fuse.smbnetfs", "fuse.gvfs")

Progress = Callable[[dict[str, Any]], None]


class BackupError(Exception):
    """Something the owner should read, already in their words."""


class Stopped(Exception):
    """The frame is shutting down."""


# --------------------------------------------------------------------------
# The stick
# --------------------------------------------------------------------------

def backup_root(mount: str = MOUNT_POINT) -> str:
    return os.path.join(mount, BACKUP_FOLDER)


def read_marker(mount: str) -> dict[str, Any] | None:
    try:
        with open(os.path.join(backup_root(mount), MARKER), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def list_backups(mount: str) -> list[str]:
    """The names of the zips on the stick, newest first."""
    try:
        names = os.listdir(os.path.join(backup_root(mount), SETTINGS_FOLDER))
    except OSError:
        return []
    return sorted((n for n in names if _ZIP_NAME.match(n)), reverse=True)


def zip_day(name: str) -> str:
    match = _ZIP_NAME.match(name)
    return match.group(1) if match else ""


def has_backup(mount: str) -> bool:
    return bool(list_backups(mount))


def _mounts() -> list[tuple[str, str]]:
    """``(mount point, file system)``, deepest first."""
    found = []
    with contextlib.suppress(OSError), \
            open("/proc/self/mounts", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            parts = line.split()
            if len(parts) >= 3:
                point = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), parts[1])
                found.append((point, parts[2]))
    # Later lines are mounted over earlier ones at the same place.
    found.reverse()
    found.sort(key=lambda item: len(item[0]), reverse=True)
    return found


def file_system(path: str) -> str:
    path = os.path.abspath(path)
    for point, kind in _mounts():
        if path == point or path.startswith(point.rstrip("/") + "/"):
            return kind
    return ""


def on_network(path: str) -> bool:
    return file_system(path).startswith(_NETWORK)


# --------------------------------------------------------------------------
# Names
# --------------------------------------------------------------------------

def safe_component(name: str) -> str:
    """One folder or file name, as FAT and exFAT will take it."""
    name = name.encode("utf-8", "replace").decode("utf-8")
    name = _FORBIDDEN.sub("_", name).rstrip(" .")
    if not name:
        return "_"
    return f"_{name}" if _RESERVED.match(name) else name


def safe_path(rel: str) -> str:
    return "/".join(safe_component(part) for part in rel.split("/"))


def plain_path(rel: str) -> str:
    """The same in ASCII, for a stick mounted without UTF-8 names."""
    return re.sub(r"[^\x20-\x7e]", "_", rel)


def _numbered(rel: str, n: int) -> str:
    stem, ext = os.path.splitext(rel)
    return f"{stem} ({n}){ext}"


def _inside(base: str, rel: str) -> str:
    """``base/rel``, refusing anything that would leave ``base``."""
    parts = str(rel).split("/")
    if not rel or os.path.isabs(rel) or any(p in ("", ".", "..") for p in parts):
        raise BackupError("The backup lists a file outside its own folder.")
    return os.path.join(base, *parts)


def _same_time(a: float, b: float) -> bool:
    """Modification times, as far as a stick can keep them.

    FAT stores local time in steps of two seconds, so the same file reads one
    hour off after the clocks change.  Taking that for a new version would copy
    the whole library again twice a year.
    """
    off = abs(a - b)
    return off <= 2.0 or abs(off - 3600.0) <= 2.0


# --------------------------------------------------------------------------
# What there is to back up
# --------------------------------------------------------------------------

def _full(path: str) -> str:
    return os.path.abspath(os.path.expanduser(str(path)))


def screen_configs(config: Config) -> list[tuple[str, Config]]:
    """The frame's settings and, with a second screen, that one's as well."""
    found = [("", config)]
    path = screens.second_config_path(config)
    if os.path.exists(path):
        try:
            found.append(("screen2/", Config.from_file(path)))
        except Exception as exc:
            _log.warning("backup: cannot read %s: %s", path, exc)
    return found


def picture_roots(config: Config, mount: str = MOUNT_POINT) -> tuple[list[str], list[str]]:
    """The folders to copy, and those left out because they are on the network.

    A folder inside another one is covered by it, and the stick itself is
    never part of its own backup.
    """
    wanted: list[str] = []
    for _prefix, cfg in screen_configs(config):
        for folder in cfg.library.picture_folders:
            path = _full(folder)
            if str(folder).strip() and path not in wanted:
                wanted.append(path)
    stick = _full(mount)
    keep, network = [], []
    for path in sorted(wanted):
        if path == stick or path.startswith(stick + "/"):
            continue
        if any(path.startswith(other.rstrip("/") + "/") for other in keep):
            continue
        (network if on_network(path) else keep).append(path)
    return keep, network


def _walk(root: str, *, follow: bool, skip: set[str]) -> Iterator[tuple[str, os.stat_result]]:
    """Every ordinary file under ``root`` as ``(relative path, stat)``.

    Not only the pictures: an ``.xmp`` beside a photograph or a text file with
    the names of the people in it is part of the collection too.  Hidden files
    and folders are left out, and that is where Syncthing keeps its trash.
    """
    seen: set[tuple[int, int]] = set()
    for here, dirs, files in os.walk(root, followlinks=follow):
        if follow:
            with contextlib.suppress(OSError):
                info = os.stat(here)
                if (info.st_dev, info.st_ino) in seen:
                    dirs[:] = []
                    continue
                seen.add((info.st_dev, info.st_ino))
        dirs[:] = sorted(d for d in dirs
                         if not d.startswith(".") and d != BACKUP_FOLDER
                         and os.path.join(here, d) not in skip)
        for name in sorted(files):
            if name.startswith(".") or name.lower() in ("thumbs.db", "desktop.ini"):
                continue
            full = os.path.join(here, name)
            try:
                info = os.stat(full)
            except OSError:
                continue
            if os.path.isfile(full):
                yield os.path.relpath(full, root).replace(os.sep, "/"), info


def _state_files(config: Config) -> list[tuple[str, str]]:
    """``(name in the zip, path on the frame)`` of what is not a setting."""
    library = os.path.expanduser(config.library.database)
    return [
        ("library.db3", library),
        ("geocache.db3", os.path.expanduser(config.geo.cache)),
        ("mail-state.json", os.path.join(os.path.dirname(library), "mail-state.json")),
        (JOURNAL_NAME, os.path.join(os.path.expanduser(config.library.deleted_folder),
                                    JOURNAL_NAME)),
    ]


def _config_text(config: Config) -> str:
    """The settings as saved, or as they are when nothing was ever saved."""
    with contextlib.suppress(OSError), \
            open(os.path.expanduser(config.source_path or ""), encoding="utf-8") as fh:
        return fh.read()
    import yaml

    return yaml.safe_dump(config.as_dict(), sort_keys=False, allow_unicode=True)


def _copy_database(source: str, target: str) -> None:
    """A consistent copy of a database that is in use."""
    src = sqlite3.connect(source, timeout=15.0)
    try:
        dst = sqlite3.connect(target)
        try:
            src.backup(dst, pages=2000, sleep=0.01)
            dst.execute("PRAGMA journal_mode=DELETE")
        finally:
            dst.close()
    finally:
        src.close()


# --------------------------------------------------------------------------
# Writing a backup
# --------------------------------------------------------------------------

@dataclass
class Result:
    """What one backup or one restore did."""

    pictures: int = 0
    copied: int = 0
    size: int = 0
    skipped: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    problem: str = ""


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


class _Copier:
    """Copies files so that a half-written one is never taken for a whole one."""

    def __init__(self, part_dir: str, *, stop: threading.Event | None = None,
                 guard: Callable[[], None] | None = None, pace: float = 0.0,
                 on_bytes: Callable[[int], None] | None = None):
        self.part_dir = part_dir
        self.stop = stop
        self.guard = guard or (lambda: None)
        self.pace = pace
        self.on_bytes = on_bytes or (lambda _n: None)

    def copy(self, source: str, target: str, mtime_ns: int | None = None) -> None:
        self.guard()
        part = os.path.join(self.part_dir, PART_NAME)
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(source, "rb") as src, open(part, "wb") as dst:
                while True:
                    if self.stop is not None and self.stop.is_set():
                        raise Stopped()
                    began = time.monotonic()
                    block = src.read(CHUNK)
                    if not block:
                        break
                    dst.write(block)
                    self.on_bytes(len(block))
                    if self.pace:
                        # The slideshow reads from the same card and the same
                        # USB controller; leave it a share of both.
                        time.sleep(min(0.25, (time.monotonic() - began) * self.pace))
                dst.flush()
                os.fsync(dst.fileno())
            if mtime_ns is not None:
                with contextlib.suppress(OSError, OverflowError):
                    os.utime(part, ns=(mtime_ns, mtime_ns))
            self.guard()
            os.replace(part, target)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(part)
            raise


def _write_text(path: str, text: str) -> None:
    part = path + ".part"
    with open(part, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(part, path)


def _free(path: str) -> int:
    info = os.statvfs(path)
    return info.f_bavail * info.f_frsize


def read_manifest(path: str) -> tuple[dict[str, Any], list[list[Any]]]:
    """The manifest and the list of files from one zip."""
    try:
        with zipfile.ZipFile(path) as bundle:
            manifest = json.loads(bundle.read("manifest.json"))
            files = json.loads(bundle.read("files.json"))
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        raise BackupError(f"{os.path.basename(path)} cannot be read "
                          f"({exc.__class__.__name__}).") from exc
    if not isinstance(manifest, dict) or not isinstance(files, list):
        raise BackupError(f"{os.path.basename(path)} is not a picframe3 backup.")
    if int(manifest.get("format") or 0) > FORMAT:
        raise BackupError("This backup was written by a newer picframe3. "
                          "Update this frame first.")
    return manifest, files


def _newest_readable(mount: str) -> tuple[dict[str, Any], list[list[Any]]]:
    for name in list_backups(mount):
        try:
            return read_manifest(os.path.join(backup_root(mount), SETTINGS_FOLDER, name))
        except BackupError as exc:
            _log.warning("backup: %s", exc)
    return {}, []


def share_is_on() -> bool:
    from .wizard import samba_configured

    return samba_configured()


README = """This is the backup of a picframe3 picture frame ({host}).

Pictures/   the pictures, as ordinary files. Copy or open them on any computer.
Settings/   the frame's settings and what it has learned about the pictures,
            one file for each of the last days there was a backup. These files
            contain the frame's passwords, so keep the stick in a safe place.

To get everything back onto a new SD card:

1. Write Raspberry Pi OS Lite to the card and start the Pi with it.
2. Plug this stick in.
3. Install picframe3. Setup finds this backup and asks whether to restore it.

On a frame that is already running, plug the stick in and open Settings,
Backup on the frame's web page.

Please do not rename the files and folders in here.
"""


def run_backup(config: Config, mount: str, frame_id: str, *,
               stop: threading.Event | None = None,
               progress: Progress | None = None,
               is_mounted: Callable[[str], bool] = stick_present,
               pace: float = 0.0, now: float | None = None) -> Result:
    """Bring the backup on the stick up to date.  Blocking; run it on a thread.

    Raises :class:`BackupError` when it could not be finished, with the reason
    in words the page can show.  What was copied by then stays, and the next
    run goes on from there.
    """
    result = Result()
    tell = progress or (lambda _p: None)
    base = backup_root(mount)

    def guard() -> None:
        if stop is not None and stop.is_set():
            raise Stopped()
        if not is_mounted(mount):
            raise BackupError("The stick was taken out before the backup was "
                              "finished. It carries on when the stick is back.")

    guard()
    tell({"what": "looking"})
    try:
        os.makedirs(os.path.join(base, SETTINGS_FOLDER), exist_ok=True)
        with contextlib.suppress(OSError):
            os.unlink(os.path.join(base, PART_NAME))
        first = not has_backup(mount)
        roots, entries, todo = _plan(config, mount, result, guard)
        if first and todo:
            # The settings first: a stick pulled out during the long first
            # copy already holds the part that no other device has.
            _write_settings(config, mount, roots, entries, guard, now)
        entries += _copy_pictures(base, todo, result, tell, guard, stop, pace)
        tell({"what": "settings"})
        _write_settings(config, mount, roots, entries, guard, now)
        _drop_old(base)
        result.pictures = len(entries)
        result.size = sum(int(e[3]) for e in entries)
        stamp = time.time() if now is None else now
        _write_text(os.path.join(base, "README.txt"), README.format(host=socket.gethostname()))
        write_marker(mount, frame_id, last_backup=stamp, pictures=result.pictures,
                     size=result.size)
        guard()
        os.sync()
    except OSError as exc:
        guard()                       # out of the slot: say that, not "I/O error"
        raise BackupError(_explain(exc)) from exc
    return result


def _explain(exc: OSError) -> str:
    if exc.errno == errno.ENOSPC:
        return "The stick is full. Use a bigger one."
    if exc.errno in (errno.EROFS, errno.EACCES, errno.EPERM):
        return "The frame may not write to this stick. Is it write-protected?"
    return f"The stick could not be written ({exc.strerror or exc}). It may be damaged."


def write_marker(mount: str, frame_id: str, **extra: Any) -> None:
    os.makedirs(backup_root(mount), exist_ok=True)
    _write_text(os.path.join(backup_root(mount), MARKER), json.dumps({
        "format": FORMAT, "frame_id": frame_id, "host": socket.gethostname(),
        "version": __version__, **extra}, indent=1) + "\n")


#: One picture to copy: root index, relative path, name on the stick, size,
#: modification time, and the full path it is read from.
_Todo = tuple[int, str, str, int, int, str]


def _plan(config: Config, mount: str, result: Result,
          guard: Callable[[], None]) -> tuple[list[dict[str, str]], list[list[Any]], list[_Todo]]:
    """What is on the stick already, and what has to be copied."""
    base = backup_root(mount)
    before, listed = _newest_readable(mount)
    old_roots = [r for r in before.get("roots") or [] if isinstance(r, dict)]
    known: dict[tuple[str, str], list[Any]] = {}
    for entry in listed:
        with contextlib.suppress(IndexError, TypeError, ValueError):
            known[(str(old_roots[int(entry[0])]["path"]), str(entry[1]))] = entry

    paths, network = picture_roots(config, mount)
    for path in network:
        result.notes.append(f"{path} is on a network drive, so it is not in the backup.")

    named = {str(r.get("path")): str(r.get("name")) for r in old_roots}
    taken = {SETTINGS_FOLDER.casefold(), MARKER, "readme.txt"}
    taken |= {named[p].casefold() for p in paths if p in named}
    roots: list[dict[str, str]] = []
    for path in paths:
        name = named.get(path)
        if not name:
            wish = safe_component(os.path.basename(path) or "Pictures")
            name, n = wish, 2
            while name.casefold() in taken:
                name, n = f"{wish} {n}", n + 1
            taken.add(name.casefold())
        roots.append({"path": path, "name": name})

    skip = {_full(cfg.library.deleted_folder) for _p, cfg in screen_configs(config)}
    follow = any(cfg.library.follow_links for _p, cfg in screen_configs(config))
    entries: list[list[Any]] = []
    used: set[str] = set()
    fresh: list[tuple[int, str, os.stat_result, str]] = []
    todo: list[_Todo] = []

    def on_stick(name: str) -> os.stat_result | None:
        try:
            return os.stat(_inside(base, name))
        except (OSError, BackupError):
            return None

    for index, root in enumerate(roots):
        path = root["path"]
        listing = list(_walk(path, follow=follow, skip=skip))
        guard()
        if not listing:
            # Not mounted, or a folder that lost everything at once.  Keep what
            # the last backup knew instead of recording an empty collection.
            kept = [[index, *e[1:]] for (where, _r), e in known.items() if where == path]
            if kept:
                entries += kept
                used |= {str(e[2]).casefold() for e in kept}
                result.notes.append(f"{path} is empty or missing right now. Its pictures "
                                    "from the last backup are kept.")
            continue
        for rel, info in listing:
            old = known.get((path, rel))
            name = str(old[2]) if old else ""
            if not old or name.casefold() in used:
                fresh.append((index, rel, info, path))
                continue
            used.add(name.casefold())
            there = on_stick(name)
            if (there is not None and there.st_size == info.st_size
                    and int(old[3]) == info.st_size and int(old[4]) == info.st_mtime_ns):
                entries.append([index, rel, name, info.st_size, info.st_mtime_ns])
            else:
                todo.append((index, rel, name, info.st_size, info.st_mtime_ns,
                             os.path.join(path, rel)))

    # New ones after the known ones, so that no new file takes a known name.
    for index, rel, info, path in fresh:
        wish = f"{roots[index]['name']}/{safe_path(rel)}"
        name, n = wish, 2
        while True:
            there = on_stick(name) if name.casefold() not in used else None
            if name.casefold() not in used:
                if there is None:
                    todo.append((index, rel, name, info.st_size, info.st_mtime_ns,
                                 os.path.join(path, rel)))
                    break
                if there.st_size == info.st_size and _same_time(there.st_mtime, info.st_mtime):
                    # Copied by a run that was cut short, or before the frame
                    # moved to another user name.
                    entries.append([index, rel, name, info.st_size, info.st_mtime_ns])
                    break
            # The name belongs to another picture, perhaps one that has been
            # removed from the frame since.  That one stays.
            name, n = _numbered(wish, n), n + 1
        used.add(name.casefold())
    return roots, entries, todo


def _copy_pictures(base: str, todo: list[_Todo], result: Result, tell: Progress,
                   guard: Callable[[], None], stop: threading.Event | None,
                   pace: float) -> list[list[Any]]:
    total = sum(t[3] for t in todo)
    moved = 0

    def on_bytes(n: int) -> None:
        nonlocal moved
        moved += n
        report()

    def report() -> None:
        tell({"what": "pictures", "done": done, "total": len(todo),
              "bytes": moved, "bytes_total": total})

    done = 0
    report()
    copier = _Copier(base, stop=stop, guard=guard, pace=pace, on_bytes=on_bytes)
    largest = FAT_MAX_FILE if file_system(base) in ("vfat", "msdos") else None
    entries: list[list[Any]] = []
    full = 0
    for index, rel, name, size, mtime_ns, source in todo:
        done += 1
        if largest is not None and size > largest:
            result.skipped.append(f"{os.path.basename(rel)} is larger than 4 GB, which this "
                                  "stick cannot hold. Format a stick as exFAT for it.")
            continue
        if _free(base) - SPARE < size:
            full += 1
            continue
        try:
            stored = _store(copier, base, name, source, mtime_ns)
            after = os.stat(source)
        except FileNotFoundError:
            guard()
            continue                  # removed on the frame meanwhile
        except PermissionError as exc:
            if exc.filename != source:
                raise
            result.skipped.append(f"{os.path.basename(rel)} cannot be read.")
            continue
        if (after.st_size, after.st_mtime_ns) != (size, mtime_ns):
            continue                  # still being written; next time
        entries.append([index, rel, stored, size, mtime_ns])
        result.copied += 1
        report()
    if full:
        result.problem = (f"The stick is full: {_plural(full, 'file', 'files')} did not fit. "
                          "Use a bigger one.")
    return entries


def _store(copier: _Copier, base: str, name: str, source: str, mtime_ns: int) -> str:
    """Copy one picture, under a plainer name if the stick refuses this one."""
    try:
        copier.copy(source, _inside(base, name), mtime_ns)
        return name
    except (OSError, UnicodeError) as exc:
        plain = plain_path(name)
        refused = isinstance(exc, UnicodeError) or exc.errno in (errno.EINVAL, errno.EILSEQ)
        if not refused or plain == name:
            raise
    candidate, n = plain, 2
    while os.path.lexists(_inside(base, candidate)):
        candidate, n = _numbered(plain, n), n + 1
    copier.copy(source, _inside(base, candidate), mtime_ns)
    return candidate


def _write_settings(config: Config, mount: str, roots: list[dict[str, str]],
                    entries: list[list[Any]], guard: Callable[[], None],
                    now: float | None) -> None:
    """The day's zip: built and checked on the card, then copied across."""
    stamp = time.time() if now is None else now
    with pack(config, roots, entries, stamp) as path:
        _Copier(backup_root(mount), guard=guard).copy(
            path, os.path.join(backup_root(mount), SETTINGS_FOLDER, zip_name(stamp)))


def zip_name(stamp: float) -> str:
    return time.strftime("frame-%Y-%m-%d.zip", time.localtime(stamp))


@contextlib.contextmanager
def pack(config: Config, roots: list[dict[str, str]], entries: list[list[Any]],
         stamp: float) -> Iterator[str]:
    """The settings and what the frame has learned, as one checked zip.

    Gone again when the ``with`` ends.  ``entries`` lists the pictures that are
    stored beside it, and is empty for a zip that travels on its own.
    """
    manifest = {
        "format": FORMAT, "version": __version__, "schema": SCHEMA_VERSION,
        "created": stamp, "host": socket.gethostname(),
        "home": os.path.expanduser("~"), "share": share_is_on(),
        "roots": roots, "pictures": len(entries),
        "size": sum(int(e[3]) for e in entries),
    }
    # Beside the index and not in /tmp, which is memory on Raspberry Pi OS.
    beside = os.path.dirname(os.path.expanduser(config.library.database)) or "."
    with tempfile.TemporaryDirectory(prefix="backup-", dir=beside) as work:
        path = os.path.join(work, "frame.zip")
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as bundle:
            bundle.writestr("manifest.json", json.dumps(manifest, indent=1))
            bundle.writestr("files.json", json.dumps(entries))
            for prefix, cfg in screen_configs(config):
                bundle.writestr(prefix + "config.yaml", _config_text(cfg))
                for name, source in _state_files(cfg):
                    if not os.path.exists(source):
                        continue
                    if name.endswith(".db3"):
                        copy = os.path.join(work, "copy.db3")
                        _copy_database(source, copy)
                        bundle.write(copy, prefix + name)
                        os.unlink(copy)
                    else:
                        bundle.write(source, prefix + name)
        with zipfile.ZipFile(path) as bundle:
            broken = bundle.testzip()
        if broken:
            raise BackupError(f"The settings could not be packed ({broken}).")
        yield path


def _drop_old(base: str) -> None:
    for name in list_backups(os.path.dirname(base))[KEEP_DAYS:]:
        with contextlib.suppress(OSError):
            os.unlink(os.path.join(base, SETTINGS_FOLDER, name))


def set_aside(mount: str) -> str:
    """Rename a backup that belongs to another frame, so a new one can start."""
    base = backup_root(mount)
    n = 1
    while True:
        target = f"{base}-old" + ("" if n == 1 else f"-{n}")
        if not os.path.lexists(target):
            break
        n += 1
    os.rename(base, target)
    return os.path.basename(target)


# --------------------------------------------------------------------------
# Bringing one back
# --------------------------------------------------------------------------

class _Moves:
    """Turns paths of the old frame into paths of this one.

    A new card may have another user name, and the index, the journal and the
    settings are full of absolute paths.
    """

    def __init__(self, pairs: list[tuple[str, str]]):
        self.pairs = sorted(((a.rstrip("/"), b.rstrip("/")) for a, b in pairs
                             if a.rstrip("/") and a.rstrip("/") != b.rstrip("/")),
                            key=lambda p: len(p[0]), reverse=True)

    def __bool__(self) -> bool:
        return bool(self.pairs)

    def path(self, text: str) -> str:
        for old, new in self.pairs:
            if text == old or text.startswith(old + "/"):
                return new + text[len(old):]
        return text

    def tree(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.path(value)
        if isinstance(value, list):
            return [self.tree(v) for v in value]
        if isinstance(value, dict):
            return {k: self.tree(v) for k, v in value.items()}
        return value

    def database(self, path: str) -> None:
        conn = sqlite3.connect(path)
        try:
            with conn:
                for file_id, where, folder in conn.execute(
                        "SELECT id, path, folder FROM files").fetchall():
                    new = self.path(where)
                    if new != where:
                        conn.execute("UPDATE files SET path=?, folder=? WHERE id=?",
                                     (new, self.path(folder), file_id))
                        conn.execute("UPDATE search SET path=? WHERE rowid=?", (new, file_id))
                for digest, where, seen in conn.execute(
                        "SELECT digest, path, seen_path FROM holds").fetchall():
                    conn.execute("UPDATE holds SET path=?, seen_path=? WHERE digest=?",
                                 (self.path(where), self.path(seen), digest))
                for key, value in conn.execute("SELECT key, value FROM meta").fetchall():
                    with contextlib.suppress(ValueError):
                        conn.execute("UPDATE meta SET value=? WHERE key=?",
                                     (json.dumps(self.tree(json.loads(value))), key))
        finally:
            conn.close()


def _landing(path: str, moves: _Moves) -> str:
    """Where a picture folder goes on this frame, and that it can be written."""
    wanted = moves.path(path)
    try:
        os.makedirs(wanted, exist_ok=True)
        if os.access(wanted, os.W_OK):
            return wanted
    except OSError:
        pass
    fallback = os.path.join(os.path.expanduser("~/Pictures"), os.path.basename(wanted))
    os.makedirs(fallback, exist_ok=True)
    return fallback


def restore(mount: str, name: str, target_config: str, *,
            stop: threading.Event | None = None, progress: Progress | None = None,
            is_mounted: Callable[[str], bool] = stick_present,
            pending: str = PENDING_DIR) -> Result:
    """Copy the pictures back, and lay the settings out for the next start."""
    import yaml

    tell = progress or (lambda _p: None)
    result = Result()
    if name not in list_backups(mount):
        raise BackupError("That backup is not on the stick.")
    base = backup_root(mount)
    bundle_path = os.path.join(base, SETTINGS_FOLDER, name)

    def guard() -> None:
        if stop is not None and stop.is_set():
            raise Stopped()
        if not is_mounted(mount):
            raise BackupError("The stick was taken out before everything was restored. "
                              "Plug it in and start the restore again.")

    guard()
    tell({"what": "looking"})
    manifest, files = read_manifest(bundle_path)
    if int(manifest.get("schema") or 0) > SCHEMA_VERSION:
        raise BackupError("This backup was written by a newer picframe3. "
                          "Update this frame first.")
    try:
        home = _Moves([(str(manifest.get("home") or ""), os.path.expanduser("~"))])
        roots = [str(r["path"]) for r in manifest.get("roots") or []]
        landed = [_landing(path, home) for path in roots]
        moves = _Moves([(str(manifest.get("home") or ""), os.path.expanduser("~")),
                        *zip(roots, landed, strict=True)])
        _bring_pictures(base, files, landed, result, tell, guard, stop)
        tell({"what": "settings"})
        with zipfile.ZipFile(bundle_path) as bundle:
            _stage(bundle, moves, os.path.expanduser(target_config),
                   os.path.expanduser(pending), yaml)
    except (KeyError, TypeError, zipfile.BadZipFile, yaml.YAMLError, sqlite3.Error) as exc:
        raise BackupError(f"{name} is damaged ({exc.__class__.__name__}). "
                          "Try an older one.") from exc
    except OSError as exc:
        guard()
        if exc.errno == errno.ENOSPC:
            raise BackupError("The SD card is full.") from exc
        raise BackupError(f"Restoring stopped: {exc.strerror or exc}.") from exc
    return result


def _bring_pictures(base: str, files: list[list[Any]], landed: list[str], result: Result,
                    tell: Progress, guard: Callable[[], None],
                    stop: threading.Event | None) -> None:
    todo, missing, other = [], 0, 0
    need: dict[str, int] = {}
    for index, rel, stored, size, mtime_ns in files:
        root = landed[int(index)]
        source, target = _inside(base, stored), _inside(root, rel)
        with contextlib.suppress(OSError):
            there = os.stat(target)
            if there.st_size != size:
                other += 1            # another picture has this name here; it stays
            result.pictures += there.st_size == size
            continue
        if not os.path.isfile(source):
            missing += 1
            continue
        todo.append((source, target, root, int(size), int(mtime_ns)))
        need[root] = need.get(root, 0) + int(size)
    for root, size in need.items():
        if _free(root) - 4 * SPARE < size:
            raise BackupError(f"The SD card is too small: the pictures need "
                              f"{size / 1e9:.1f} GB, and {_free(root) / 1e9:.1f} GB are free.")
    total, moved, done = sum(t[3] for t in todo), 0, 0

    def report(n: int = 0) -> None:
        nonlocal moved
        moved += n
        tell({"what": "pictures", "done": done, "total": len(todo),
              "bytes": moved, "bytes_total": total})

    report()
    for source, target, root, size, mtime_ns in todo:
        done += 1
        _Copier(root, stop=stop, guard=guard, on_bytes=report).copy(source, target, mtime_ns)
        result.copied += 1
        result.size += size
    result.pictures += result.copied
    if missing:
        result.notes.append(f"{_plural(missing, 'picture is', 'pictures are')} listed in the "
                            "backup but not on the stick.")
    if other:
        result.notes.append(f"{_plural(other, 'picture', 'pictures')} on this frame had the same "
                            "name but were different. They were left as they are.")


def _keep_own_paths(data: dict, own: Config) -> list[str]:
    """Folders in uploaded settings that this frame would not accept from its page.

    A stick is plugged in by somebody standing at the frame.  A file can be sent
    by anything on the network, so its folders go through the same check as one
    typed into the settings page, and this frame's own value stays otherwise.
    """
    from .uischema import PATH_KEYS, check_path_setting

    kept = []
    config = Config.from_dict(data)
    for key in sorted(PATH_KEYS):
        section, _, name = key.partition(".")
        if check_path_setting(key, getattr(getattr(config, section), name), own):
            data.setdefault(section, {})[name] = getattr(getattr(own, section), name)
            kept.append(key)
    return kept


def _stage(bundle: zipfile.ZipFile, moves: _Moves, target_config: str, pending: str,
           yaml: Any, own: Config | None = None) -> None:
    shutil.rmtree(pending, ignore_errors=True)
    os.makedirs(pending, mode=0o700, exist_ok=True)
    names = set(bundle.namelist())
    plan: list[dict[str, str]] = []

    def stage(kind: str, name: str, target: str, data: bytes | None = None) -> str:
        path = os.path.join(pending, f"{len(plan)}-{os.path.basename(name)}")
        with open(path, "wb") as fh:
            if data is not None:
                fh.write(data)
            else:
                with bundle.open(name) as src:
                    shutil.copyfileobj(src, fh, CHUNK)
            fh.flush()
            os.fsync(fh.fileno())
        plan.append({"kind": kind, "from": path, "to": target})
        return path

    for prefix, target in (("", target_config),
                           ("screen2/", os.path.join(os.path.dirname(target_config),
                                                     screens.SECOND_CONFIG_NAME))):
        if prefix + "config.yaml" not in names:
            if not prefix:
                raise KeyError("config.yaml")
            continue
        data = moves.tree(yaml.safe_load(bundle.read(prefix + "config.yaml")) or {})
        if own is not None and (kept := _keep_own_paths(data, own)):
            if prefix:
                continue              # nothing of its own to fall back to
            _log.warning("restore: %s from the file is not allowed here; this frame's "
                         "own setting stays", ", ".join(kept))
        config = Config.from_dict(data)
        stage("config", prefix + "config.yaml", target,
              yaml.safe_dump(data, sort_keys=False, allow_unicode=True).encode("utf-8"))
        for name, place in _state_files(config):
            if prefix + name not in names:
                continue
            if name == "library.db3":
                path = stage("database", prefix + name, place)
                if moves:
                    moves.database(path)
            elif name.endswith(".db3"):
                stage("database", prefix + name, place)
            elif name == JOURNAL_NAME:
                stage("journal", prefix + name, place,
                      _translate_journal(bundle.read(prefix + name), moves))
            else:
                stage("file", prefix + name, place)
    _write_text(os.path.join(pending, PENDING_PLAN), json.dumps(plan, indent=1))


# -- a zip on its own, without a stick ------------------------------------

def look_into(path: str) -> dict[str, Any]:
    """What an uploaded zip holds, and how many of its pictures are here.

    The pictures travel separately, by Syncthing or by hand.  Restoring before
    they are back is allowed but not clever: the index forgets pictures it
    cannot find, and their play history with them.  So the page shows both
    numbers.
    """
    try:
        manifest, _files = read_manifest(path)
    except BackupError as exc:
        if isinstance(exc.__cause__, (zipfile.BadZipFile, KeyError, ValueError)):
            raise BackupError("This file is not a picframe3 backup, or it is damaged. "
                              "The right one is called frame-, then a date, then .zip.") from exc
        raise
    if int(manifest.get("schema") or 0) > SCHEMA_VERSION:
        raise BackupError("This backup was written by a newer picframe3. "
                          "Update this frame first.")
    moves = _Moves([(str(manifest.get("home") or ""), os.path.expanduser("~"))])
    known = here = 0
    beside = os.path.dirname(path)
    try:
        with zipfile.ZipFile(path) as bundle:
            if "config.yaml" not in bundle.namelist():
                raise BackupError("This file is not a picframe3 backup.")
            if sum(i.file_size for i in bundle.infolist()) > _free(beside) - SPARE:
                raise BackupError("There is not enough room on the SD card for this backup.")
            if bundle.testzip():
                raise BackupError("This file is damaged. Try an older one.")
            if "library.db3" in bundle.namelist():
                with tempfile.TemporaryDirectory(prefix="look-", dir=beside) as work:
                    copy = os.path.join(work, "library.db3")
                    with bundle.open("library.db3") as src, open(copy, "wb") as dst:
                        shutil.copyfileobj(src, dst, CHUNK)
                    conn = sqlite3.connect(copy)
                    try:
                        for (where,) in conn.execute("SELECT path FROM files"):
                            known += 1
                            here += os.path.exists(moves.path(where))
                    finally:
                        conn.close()
    except (zipfile.BadZipFile, sqlite3.Error, OSError, RuntimeError) as exc:
        raise BackupError("This file is damaged. Try an older one.") from exc
    return {"host": str(manifest.get("host") or ""), "created": manifest.get("created"),
            "day": time.strftime("%Y-%m-%d", time.localtime(float(manifest.get("created") or 0))),
            "pictures": known, "here": here}


def new_upload() -> str:
    """A private file beside the index for a zip on its way in."""
    folder = os.path.expanduser(os.path.dirname(PENDING_DIR))
    os.makedirs(folder, exist_ok=True)
    if _free(folder) < 2 * SPARE:
        raise BackupError("The SD card is full.")
    handle, path = tempfile.mkstemp(prefix="upload-", suffix=".zip", dir=folder)
    os.close(handle)
    return path


def clear_uploads() -> None:
    """Take away what was uploaded and never decided on before the frame stopped.

    There are passwords in it, and nothing else would ever look at it again.
    """
    folder = os.path.expanduser(os.path.dirname(PENDING_DIR))
    with contextlib.suppress(OSError):
        for name in os.listdir(folder):
            if name.startswith("upload-") and name.endswith(".zip"):
                os.unlink(os.path.join(folder, name))


def restore_file(path: str, target_config: str, own: Config, *,
                 pending: str = PENDING_DIR) -> None:
    """Lay the settings and the index from one zip out for the next start."""
    import yaml

    manifest, _files = read_manifest(path)
    moves = _Moves([(str(manifest.get("home") or ""), os.path.expanduser("~"))])
    try:
        with zipfile.ZipFile(path) as bundle:
            _stage(bundle, moves, os.path.expanduser(target_config),
                   os.path.expanduser(pending), yaml, own)
    except (KeyError, TypeError, AttributeError, zipfile.BadZipFile, yaml.YAMLError,
            sqlite3.Error) as exc:
        raise BackupError(f"This file is damaged ({exc.__class__.__name__}). "
                          "Try an older one.") from exc
    except OSError as exc:
        raise BackupError(f"Restoring stopped: {exc.strerror or exc}.") from exc


def _translate_journal(data: bytes, moves: _Moves) -> bytes:
    if not moves:
        return data
    lines = []
    for line in data.decode("utf-8", "replace").splitlines():
        with contextlib.suppress(ValueError):
            line = json.dumps(moves.tree(json.loads(line)), ensure_ascii=False)
        lines.append(line)
    return ("\n".join(lines) + "\n").encode("utf-8")


def finish_pending(pending: str = PENDING_DIR) -> bool:
    """Swap restored settings and index in.  Called before anything opens them.

    What was there is kept beside it as ``….before-restore``.  Interrupted, it
    carries on at the next start: a file already moved is no longer in the
    folder, and the plan goes last.
    """
    pending = os.path.expanduser(pending)
    plan_path = os.path.join(pending, PENDING_PLAN)
    try:
        with open(plan_path, encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, ValueError):
        return False
    for item in plan:
        source, target = str(item["from"]), str(item["to"])
        if not os.path.exists(source):
            continue
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        if item["kind"] == "journal":
            _merge_journal(source, target)
            continue
        if item["kind"] == "database":
            # A leftover write-ahead log would be replayed into the new file.
            for tail in ("-wal", "-shm"):
                with contextlib.suppress(OSError):
                    os.unlink(target + tail)
        if os.path.exists(target):
            os.replace(target, target + ".before-restore")
        beside = target + ".restoring"
        shutil.copyfile(source, beside)
        if item["kind"] == "config":
            os.chmod(beside, 0o600)
        with open(beside, "rb") as fh:
            os.fsync(fh.fileno())
        os.replace(beside, target)
        os.unlink(source)
    shutil.rmtree(pending, ignore_errors=True)
    return True


def _merge_journal(source: str, target: str) -> None:
    """The restored lines, then those only this frame has."""
    with open(source, encoding="utf-8", errors="replace") as fh:
        lines = [line.rstrip("\n") for line in fh if line.strip()]
    with contextlib.suppress(OSError), open(target, encoding="utf-8", errors="replace") as fh:
        have = set(lines)
        lines += [line.rstrip("\n") for line in fh
                  if line.strip() and line.rstrip("\n") not in have]
    _write_text(target, "\n".join(lines) + ("\n" if lines else ""))
    os.unlink(source)


# --------------------------------------------------------------------------
# The running frame
# --------------------------------------------------------------------------

def when(stamp: float | None, now: float | None = None) -> str:
    """``today``, ``yesterday``, ``5 days ago``."""
    if not stamp:
        return "never"
    now = time.time() if now is None else now
    days = (time.mktime(time.strptime(time.strftime("%Y-%m-%d", time.localtime(now)), "%Y-%m-%d"))
            - time.mktime(time.strptime(time.strftime("%Y-%m-%d", time.localtime(stamp)),
                                        "%Y-%m-%d"))) / 86400
    days = round(days)
    return "today" if days <= 0 else "yesterday" if days == 1 else f"{days} days ago"


class Backups:
    """Notices the frame's stick, backs up when it is time, and says so."""

    def __init__(self, app: Any):
        self.app = app
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._progress: dict[str, Any] = {}
        self._doing = ""
        self._error = ""
        self._restored: dict[str, Any] | None = None
        self._present: bool | None = None
        self._not_before = time.monotonic() + SETTLE_SECONDS
        #: The last backup was cut short, so the next one does not wait a day.
        self._unfinished = False
        #: An uploaded zip that waits for "Restore", and what is in it.
        self._file: dict[str, Any] | None = None
        from .backup_sync import SyncBackup

        #: The second way, for a frame whose USB ports are out of reach.
        self.sync = SyncBackup(self)
        #: How the restart after a restore is asked for (set by the frame).
        self.restart: Callable[[], None] = lambda: None

    # -- what is known -----------------------------------------------------
    @property
    def available(self) -> bool:
        return screens.screen_number() != 2 and self.app.library is not None

    @property
    def mount(self) -> str:
        return self.app.usb_mount

    def _in(self) -> bool:
        return bool(self.app._is_mounted(self.mount))

    def busy(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def frame_id(self) -> str:
        """This frame's id, made the first time it is needed."""
        state = self.app.library.get_state(STATE_FRAME) or {}
        if not state.get("id"):
            state = {"id": uuid.uuid4().hex, "on": False}
            self.app.library.set_state(STATE_FRAME, state)
        return str(state["id"])

    def switched_on(self) -> bool:
        return bool((self.app.library.get_state(STATE_FRAME) or {}).get("on"))

    def _switch(self, on: bool) -> None:
        self.app.library.set_state(STATE_FRAME, {"id": self.frame_id(), "on": on})

    def last(self) -> dict[str, Any]:
        return self.app.library.get_state(STATE_LAST) or {}

    def stick(self) -> dict[str, Any]:
        """What is in the slot: ``none``, ``new``, ``ours``, ``other`` or ``locked``."""
        if not self._in():
            return {"kind": "none"}
        marker = read_marker(self.mount) or {}
        names = list_backups(self.mount)
        info: dict[str, Any] = {
            "backups": [{"name": n, "day": zip_day(n)} for n in names],
            "host": str(marker.get("host") or ""),
            "last_backup": marker.get("last_backup"),
            "pictures": marker.get("pictures"),
            "size": marker.get("size"),
        }
        with contextlib.suppress(OSError):
            info["free"] = _free(self.mount)
        if marker.get("frame_id") and marker["frame_id"] == self.frame_id():
            info["kind"] = "ours"
        elif marker or names:
            info["kind"] = "other"
        else:
            info["kind"] = "new"
        if not os.access(self.mount, os.W_OK):
            info["locked"] = True
        return info

    def status(self) -> dict[str, Any]:
        """Everything the settings page shows.  Reads the stick: use a thread."""
        if not self.available:
            return {"available": False}
        last, stick = self.last(), self.stick()
        written = float(stick.get("last_backup") or 0)
        if stick["kind"] == "ours" and written > float(last.get("at") or 0) + 60:
            # Just restored: the index in a backup is from before it finished.
            last = {"at": written, "pictures": stick.get("pictures"), "size": stick.get("size")}
        stamp = last.get("at")
        roots, network = picture_roots(self.app.config, self.mount)
        size = self.app.library.connect().execute(
            "SELECT COALESCE(SUM(size), 0) FROM files").fetchone()[0]
        return {
            "available": True,
            "on": self.switched_on(),
            "stick": stick,
            "running": self._doing if self.busy() else "",
            "progress": dict(self._progress) if self.busy() else {},
            "error": self._error,
            "restored": self._restored,
            "size": int(size),
            "network": network,
            "folders": roots,
            "last": {**last, "when": when(stamp)} if stamp else None,
            "sync": self.sync.status(),
            "file": ({k: v for k, v in self._file.items() if k != "path"}
                     if self._file else None),
            "stale": bool(self.switched_on() and stamp
                          and time.time() - float(stamp) > STALE_AFTER),
        }

    def alert(self) -> bool:
        """Whether somebody should look at the Backup page."""
        if not self.available:
            return False
        if self.sync.alert():
            return True
        if not self.switched_on():
            return False
        last = self.last()
        old = last.get("at") and time.time() - float(last["at"]) > STALE_AFTER
        return bool(self._error or last.get("problem") or last.get("skipped") or old)

    # -- doing something ---------------------------------------------------
    def look(self) -> None:
        """Every few seconds: is the frame's stick in, and is a backup due?"""
        if not self.available:
            return
        present = self._in()
        if self._present is None and self._file is None:
            clear_uploads()
        if present != self._present:
            if present and self._present is not None:
                # Plugged in just now: that is somebody waiting for it.
                self._not_before = time.monotonic() + 5.0
                self._error = ""
            self._present = present
        if not self.busy() and self.sync.due():
            self.sync.start()
        self.sync.look()
        if (not present or self.busy() or not self.switched_on()
                or time.monotonic() < self._not_before):
            return
        marker = read_marker(self.mount) or {}
        if marker.get("frame_id") != self.frame_id():
            return
        # "Not within the last twenty hours" also covers a clock that has gone
        # back: a Pi has no battery and may start in the past.
        recent = 0 <= time.time() - float(marker.get("last_backup") or 0) < DUE_AFTER
        if recent and not self._unfinished:
            return
        self.start()

    def _need_stick(self) -> dict[str, Any]:
        if not self.available:
            raise BackupError("Backups are made by screen 1. Open its page.")
        if self.busy():
            raise BackupError("The frame is still busy with a backup.")
        info = self.stick()
        if info["kind"] == "none":
            raise BackupError("There is no USB stick in the frame.")
        return info

    def use(self) -> None:
        """Take the stick that is in for this frame's backups, and start."""
        info = self._need_stick()
        if info.get("locked"):
            raise BackupError("The frame may not write to this stick. "
                              "Is it write-protected?")
        try:
            if info["kind"] == "other":
                kept = set_aside(self.mount)
                _log.info("the other frame's backup on this stick is now in %s", kept)
            if info["kind"] != "ours":
                write_marker(self.mount, self.frame_id())
        except OSError as exc:
            raise BackupError(_explain(exc)) from exc
        self._switch(True)
        self.start()

    def stop_using(self) -> None:
        """No more backups.  What is on the stick stays there."""
        self._switch(False)
        if self._doing == "backup":
            self.cancel()

    def start(self) -> None:
        if self._need_stick()["kind"] != "ours":
            raise BackupError("This stick is not used for this frame's backups yet.")
        self._run("backup", self._backup)

    def start_restore(self, name: str) -> None:
        self._need_stick()
        if screens.screen_number():
            raise BackupError("Switch the second screen off first, then restore.")
        if name not in list_backups(self.mount):
            raise BackupError("That backup is not on the stick.")
        self._run("restore", lambda: self._restore(name))

    def take_file(self, path: str) -> None:
        """An uploaded zip: look into it, and keep it until somebody decides."""
        self.drop_file()
        try:
            self._file = {**look_into(path), "path": path}
        except BackupError:
            with contextlib.suppress(OSError):
                os.unlink(path)
            raise

    def drop_file(self) -> None:
        old, self._file = self._file, None
        if old:
            with contextlib.suppress(OSError):
                os.unlink(old["path"])

    def restore_file(self) -> None:
        if not self.available:
            raise BackupError("Backups are made by screen 1. Open its page.")
        if screens.screen_number():
            raise BackupError("Switch the second screen off first, then restore.")
        if not self._file:
            raise BackupError("Choose a file first.")
        self._run("restore", self._restore_file)

    def _restore_file(self) -> None:
        self._tell({"what": "settings"})
        target = self.app.config.source_path or "~/.config/picframe3/config.yaml"
        restore_file(self._file["path"], target, self.app.config)
        _log.info("restored the settings of %s from a file; restarting", self._file["day"])
        self.drop_file()
        self.restart()

    def _run(self, doing: str, work: Callable[[], None]) -> None:
        with self._lock:
            if self.busy():
                raise BackupError("The frame is still busy with a backup.")
            self._stop.clear()
            self._doing, self._error, self._progress = doing, "", {"what": "looking"}
            self._thread = threading.Thread(target=self._guarded, args=(work,),
                                            name=f"picframe3-{doing}", daemon=True)
            self._thread.start()

    def _guarded(self, work: Callable[[], None]) -> None:
        with contextlib.suppress(OSError, AttributeError):
            # This thread only: the slideshow comes first.
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)
        try:
            work()
        except Stopped:
            _log.info("%s stopped", self._doing)
        except BackupError as exc:
            self._failed(str(exc))
        except Exception as exc:
            _log.exception("%s failed", self._doing)
            self._failed(f"Something went wrong ({exc.__class__.__name__}). "
                         "The log says more.")

    def _failed(self, message: str) -> None:
        self._error = message
        self._not_before = time.monotonic() + RETRY_AFTER
        _log.warning("%s: %s", self._doing, message)

    def _tell(self, progress: dict[str, Any]) -> None:
        self._progress = progress

    def _backup(self) -> None:
        began = time.monotonic()
        self._unfinished = True
        result = run_backup(self.app.config, self.mount, self.frame_id(), stop=self._stop,
                            progress=self._tell, is_mounted=self.app._is_mounted, pace=0.3)
        self._unfinished = False
        self.app.library.set_state(STATE_LAST, {
            "at": time.time(), "pictures": result.pictures, "copied": result.copied,
            "size": result.size, "skipped": result.skipped[:20],
            "skipped_total": len(result.skipped), "notes": result.notes,
            "problem": result.problem,
        })
        _log.info("backup finished in %.0f s: %d files, %d of them new%s",
                  time.monotonic() - began, result.pictures, result.copied,
                  f"; {result.problem}" if result.problem else "")

    def _restore(self, name: str) -> None:
        target = self.app.config.source_path or "~/.config/picframe3/config.yaml"
        result = restore(self.mount, name, target, stop=self._stop, progress=self._tell,
                         is_mounted=self.app._is_mounted)
        self._restored = {"pictures": result.pictures, "copied": result.copied,
                          "notes": result.notes}
        _log.info("restored %s: %d pictures copied; restarting", name, result.copied)
        self.restart()

    def cancel(self, timeout: float = 10.0) -> None:
        """Stop what is running; called when the frame shuts down."""
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout)
