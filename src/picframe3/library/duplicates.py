"""The same file more than once.

A frame fed by Syncthing, a phone, a mailbox and the odd USB stick ends up with
the same photograph in two or three folders.  This finds them: files that are
**exactly** the same bytes.  A picture that was resized, cropped or saved again
is a different file and is not looked for -- that needs a comparison of the
pictures themselves, which is the wrong job for a Pi.

How it stays cheap.  Two files of different sizes cannot be the same file, and
the library already knows every size, so only files that share their size with
another one are read at all.  On a library where nothing was ever copied that is
nobody; on a library with a few hundred copies it is those few hundred, once.
A digest that was worked out is remembered while the file stays as it was, so
asking again after removing a few costs nothing.

It only *finds*.  Removing is the frame's own removal -- the Removed tab, the
journal, restore -- see :meth:`picframe3.app.PicFrame._remove_duplicates`.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from typing import Any

from .digest import file_digest

_log = logging.getLogger(__name__)

#: A name that says "this is the extra one": ``IMG_1 (1).jpg``, ``IMG_1 copy``,
#: ``IMG_1 Kopie``, what Syncthing and a restore add.  Searched in the name
#: without its extension.
_COPY_NAME = re.compile(r"(\(\d+\)|copy|kopie|-restored)", re.IGNORECASE)


def _rank(record: Any) -> tuple:
    """Which copy to keep, first wins.

    Identical files carry identical tags, titles and dates inside, so nothing
    in the picture can tell them apart; only the name and the place can.  A
    name that does not look like a copy first, then the one that has been there
    longest, then the shorter path (nearer the top of the library).  It is a
    suggestion: the page lets you pick another.
    """
    stem = os.path.splitext(record.basename or "")[0]
    return (bool(_COPY_NAME.search(stem)), record.mtime or 0.0,
            len(record.path or ""), record.id)


def suggest_keep(records: list[Any]) -> Any:
    """The copy that should stay, out of identical ones."""
    return min(records, key=_rank)


def _file_entry(record: Any, *, keep: bool) -> dict[str, Any]:
    return {
        "id": record.id,
        "path": record.path,
        "folder": record.folder,
        "basename": record.basename,
        "mtime": record.mtime,
        "size": record.size,
        "is_video": bool(record.is_video),
        "play_count": record.play_count or 0,
        "keep": keep,
    }


class DuplicateFinder:
    """Looks for identical files in the index, in a thread of its own.

    One instance per frame.  :meth:`start` returns at once; :meth:`status`
    says how far it is and, when it has finished, lists the groups.
    """

    def __init__(self, library: Any):
        self.library = library
        self._lock = threading.Lock()
        self._digests: dict[tuple[str, int, int], str] = {}
        self._state = "idle"
        self._done = 0
        self._total = 0
        self._started: float | None = None
        self._finished: float | None = None
        self._error = ""
        self._unreadable = 0
        self._groups: list[list[dict[str, Any]]] = []

    # -- what a file is ----------------------------------------------------
    def digest_of(self, path: str) -> str | None:
        """SHA-256 of a file, from memory when it has not changed since.

        Keyed on the file as the disk has it right now (size and modification
        time), not on what the index remembers, so a file that was replaced
        under the same name is read again.
        """
        try:
            st = os.stat(path)
        except OSError:
            return None
        key = (path, st.st_size, st.st_mtime_ns)
        with self._lock:
            known = self._digests.get(key)
        if known:
            return known
        digest = file_digest(path)
        if digest:
            with self._lock:
                self._digests[key] = digest
        return digest

    # -- running -----------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._state == "running"

    def start(self) -> bool:
        """Begin a check in the background.  ``False`` if one is under way."""
        with self._lock:
            if self._state == "running":
                return False
            self._state = "running"
            self._done = self._total = self._unreadable = 0
            self._started, self._finished, self._error = time.time(), None, ""
            self._groups = []
        threading.Thread(target=self.run, name="duplicates", daemon=True).start()
        return True

    def run(self) -> None:
        """The check itself.  Blocking; :meth:`start` calls it in a thread."""
        with self._lock:
            self._state = "running"
            if self._started is None:
                self._started = time.time()
        try:
            records = self.library.shared_size_records()
            with self._lock:
                self._total = len(records)
            by_digest: dict[str, list[Any]] = {}
            for record in records:
                digest = self.digest_of(record.path)
                with self._lock:
                    self._done += 1
                    if digest is None:
                        # Gone from the disk or unreadable: not a duplicate of
                        # anything that can be shown, and not worth a warning.
                        self._unreadable += 1
                        continue
                by_digest.setdefault(digest, []).append(record)
            groups = []
            for members in by_digest.values():
                if len(members) < 2:
                    continue
                keep = suggest_keep(members)
                ordered = [keep] + sorted((m for m in members if m is not keep),
                                          key=_rank)
                groups.append([_file_entry(m, keep=m is keep) for m in ordered])
            # The biggest saving first: that is the group worth a look.
            groups.sort(key=lambda g: (-(g[0]["size"] * (len(g) - 1)), g[0]["path"]))
            with self._lock:
                self._groups = groups
                self._state = "done"
                self._finished = time.time()
            _log.info("duplicate check: %d file(s) read, %d group(s) of identical files",
                      len(records), len(groups))
        except Exception as exc:  # the page shows it; a thread must not die silently
            _log.exception("duplicate check failed")
            with self._lock:
                self._state = "failed"
                self._error = str(exc) or exc.__class__.__name__
                self._finished = time.time()

    # -- what it found -----------------------------------------------------
    def status(self, limit: int = 100) -> dict[str, Any]:
        with self._lock:
            groups = self._groups
            extra = sum(len(g) - 1 for g in groups)
            wasted = sum(g[0]["size"] * (len(g) - 1) for g in groups)
            return {
                "state": self._state,
                "done": self._done,
                "total": self._total,
                "started_at": self._started,
                "finished_at": self._finished,
                "error": self._error,
                "unreadable": self._unreadable,
                "group_count": len(groups),
                "extra_files": extra,
                "wasted_bytes": wasted,
                "groups": groups[:max(0, int(limit))],
            }

    def suggestions(self) -> list[dict[str, Any]]:
        """Every group as it would be settled by the suggestions: keep one."""
        with self._lock:
            return [{"keep": g[0]["id"], "remove": [f["id"] for f in g[1:]]}
                    for g in self._groups]

    def drop(self, ids: set[int]) -> None:
        """Take files that have been removed out of the results.

        A group that is left with one file is settled and goes too.
        """
        if not ids:
            return
        with self._lock:
            kept = []
            for group in self._groups:
                rest = [f for f in group if f["id"] not in ids]
                if len(rest) >= 2:
                    for i, entry in enumerate(rest):
                        entry["keep"] = i == 0
                    kept.append(rest)
            self._groups = kept
