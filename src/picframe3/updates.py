"""Is there a newer picframe3, and installing it from the settings page.

Two separate jobs, deliberately kept apart.

**Looking.**  Once a day the frame reads the version number of the code on
GitHub and compares it with its own.  That is one small HTTPS request for a
text file, done on a background thread, never in the render loop -- and the
answer goes into the state document and nowhere else.  No notification, no
Home Assistant entity, no line on the screen: the owner asked for a quiet note
on the settings page, beside the version, and that is all this produces.

**Installing.**  The frame cannot update itself while it is running: the
installer restarts it, and a process that restarts its own service is killed
halfway through by the very restart it asked for.  So the work is done by a
fixed oneshot unit, ``picframe3-update@<user>``, which runs outside the
frame's own service and which a polkit rule lets this one user start (the same
pattern as the Syncthing switch).  The unit runs ``update-helper.sh``, which
keeps a copy of the current version, runs the very installer the README tells
people to run, waits for the new version to come up, and puts the old one back
if it does not -- or if the update is stopped halfway.  An update cut off by a
power cut is undone by the frame's own unit before its next start.  What it is doing is written to a small status file that this
module reads, so the settings page can say "Updating…", "Updated from 3.17.0
to 3.18.0" or "The update did not work, the frame stayed on 3.17.0".
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from . import __version__

_log = logging.getLogger(__name__)

REPO = "sapnho/Digital-Picture-Frame-Pi-2026"
BRANCH = "main"
#: The file whose ``version =`` line says what is on GitHub.  pyproject.toml
#: rather than a release or a tag: the installer installs whatever is on the
#: main branch, so the main branch is what "newer" has to mean.
LATEST_URL = f"https://raw.githubusercontent.com/{REPO}/{BRANCH}/pyproject.toml"
#: The update as the README and INSTALL.md give it, for a frame that cannot
#: update itself from the page.
INSTALL_COMMAND = (f"curl -fsSL https://raw.githubusercontent.com/{REPO}/{BRANCH}"
                   f"/packaging/install.sh | bash")

#: Once a day is plenty for a picture frame, and kind to GitHub.
CHECK_INTERVAL = 24 * 3600.0
#: After a failed look (no network yet, GitHub busy) try again sooner.
RETRY_INTERVAL = 30 * 60.0
#: The first look waits a little: at boot the Wi-Fi is often not up yet, and a
#: failed first look would otherwise mean no answer for half an hour.
FIRST_CHECK_DELAY = 120.0

#: Where the helper and the frame meet.  Inside the frame's own data folder,
#: which both of them can write because both run as the frame's user.
STATE_DIR = "~/.local/share/picframe3/update"
STATUS_FILE = "status.json"
LOG_FILE = "update.log"
#: Written by a frame that has come up properly: its version and its process
#: id.  The helper waits for this before it calls an update a success.
READY_FILE = "running"

UNIT = "picframe3-update@{user}.service"
UNIT_FILE = "/etc/systemd/system/picframe3-update@.service"

#: A helper that is still "running" after this long was killed (a power cut,
#: a reboot) rather than still working: the unit's own timeout is an hour.
STALE_AFTER = 70 * 60.0
#: How long the settings page keeps mentioning an update that has finished.
SHOW_DONE_FOR = 2 * 24 * 3600.0
SHOW_FAILED_FOR = 7 * 24 * 3600.0

_VERSION_LINE = re.compile(r'^\s*version\s*=\s*"([^"]+)"', re.MULTILINE)


class UpdateError(RuntimeError):
    """Something the settings page should show as it is."""


# --------------------------------------------------------------------------
# Versions
# --------------------------------------------------------------------------

def parse_version(text: str | None) -> tuple[int, ...] | None:
    """``"3.17.0"`` -> ``(3, 17, 0)``.  None for anything that is not one."""
    if not text:
        return None
    match = re.match(r"^\s*v?(\d+(?:\.\d+)*)", str(text))
    if not match:
        return None
    return tuple(int(part) for part in match.group(1).split("."))


def is_newer(latest: str | None, current: str | None) -> bool:
    """Whether ``latest`` is a later version than ``current``.

    Unreadable on either side means no: telling someone to update on the
    strength of a version number nobody could read is worse than saying
    nothing.
    """
    new, old = parse_version(latest), parse_version(current)
    if new is None or old is None:
        return False
    width = max(len(new), len(old))
    return new + (0,) * (width - len(new)) > old + (0,) * (width - len(old))


def fetch_latest(timeout: float = 10.0, url: str = LATEST_URL) -> str:
    """The version number of the code on GitHub.  Raises UpdateError."""
    request = urllib.request.Request(url, headers={
        "User-Agent": f"picframe3/{__version__} (update check)",
        "Cache-Control": "no-cache",
    })
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            text = response.read(64 * 1024).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        raise UpdateError(f"GitHub answered {exc.code}") from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        reason = getattr(exc, "reason", exc)
        raise UpdateError(f"could not reach GitHub ({reason})") from exc
    match = _VERSION_LINE.search(text)
    if not match or parse_version(match.group(1)) is None:
        raise UpdateError("GitHub's copy names no version")
    return match.group(1).strip()


# --------------------------------------------------------------------------
# Paths and the helper's files
# --------------------------------------------------------------------------

def state_dir() -> str:
    return os.path.expanduser(STATE_DIR)


def user_name() -> str:
    import getpass

    return os.environ.get("SUDO_USER") or getpass.getuser()


def unit_name(user: str | None = None) -> str:
    return UNIT.format(user=user or user_name())


def read_status(path: str | None = None) -> dict[str, Any]:
    """The helper's last word, or {} if it has never run."""
    path = path or os.path.join(state_dir(), STATUS_FILE)
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def read_log_tail(lines: int = 40, path: str | None = None) -> str:
    """The end of the helper's log, for the "what went wrong" link."""
    path = path or os.path.join(state_dir(), LOG_FILE)
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()[-64 * 1024:]
    except OSError:
        return ""
    # The installer colours its output for a terminal; a web page wants text.
    text = re.sub(r"\x1b\[[0-9;]*m", "", text)
    return "\n".join(text.splitlines()[-lines:])


def mark_running(version: str = __version__, pid: int | None = None,
                 directory: str | None = None, name: str | None = None) -> None:
    """Say "this version is up and running" for the helper to find.

    Written once the frame has its screen and its playlist.  The helper
    compares both the version and the process id with what systemd says is
    running, so an old file left over from the previous version cannot be
    taken for the new one having started.
    """
    directory = directory or state_dir()
    try:
        os.makedirs(directory, exist_ok=True)
        target = os.path.join(directory, name or READY_FILE)
        tmp = target + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(f"{version} {pid or os.getpid()}\n")
        os.replace(tmp, target)
    except OSError:
        _log.debug("could not write the running marker", exc_info=True)


def is_running(version: str, pid: int, directory: str | None = None,
               name: str | None = None) -> bool:
    """Whether the marker says exactly this version in exactly this process."""
    path = os.path.join(directory or state_dir(), name or READY_FILE)
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().split() == [version, str(pid)]
    except OSError:
        return False


def job_view(status: dict[str, Any], current: str,
             now: float | None = None) -> dict[str, Any]:
    """What the settings page should say about the last update, if anything.

    The status file outlives the update that wrote it, so this decides what is
    still news: an update in progress always is, a finished one is for a day
    or two, a failed one for a week.  A helper still "running" long after the
    unit's own timeout was cut off (a power cut, a reboot) and is reported as
    interrupted rather than as working for ever.
    """
    if not status:
        return {}
    now = time.time() if now is None else now
    state = str(status.get("state") or "")
    updated = float(status.get("updated") or status.get("started") or 0)
    age = now - updated if updated else float("inf")
    view = {
        "state": state,
        "from": str(status.get("from") or ""),
        "to": str(status.get("to") or ""),
        "message": str(status.get("message") or ""),
        "started": float(status.get("started") or 0),
        "updated": updated,
    }
    if state == "running":
        if age > STALE_AFTER:
            view["state"] = "failed"
            view["message"] = ("The update was interrupted, probably by a restart "
                               "or a power cut.")
            if age > SHOW_FAILED_FOR:
                return {}
        return view
    if state == "done":
        return view if age <= SHOW_DONE_FOR else {}
    if state == "failed":
        return view if age <= SHOW_FAILED_FOR else {}
    return {}


# --------------------------------------------------------------------------
# The running frame's view of all this
# --------------------------------------------------------------------------

class UpdateCheck:
    """Whether there is a newer version, refreshed on a background thread.

    :meth:`snapshot` is called from inside the frame's state, several times a
    second during a transition, so it does no network and almost no file I/O:
    the look at GitHub happens on a thread when it is due, and the helper's
    status file is read at most every few seconds.
    """

    def __init__(self, enabled: bool = True, *, current: str = __version__,
                 fetch: Callable[[], str] = fetch_latest,
                 directory: str | None = None,
                 first_delay: float = FIRST_CHECK_DELAY) -> None:
        self.enabled = enabled
        self.current = current
        self._fetch = fetch
        self._dir = directory
        self._lock = threading.Lock()
        self._busy = False
        self._latest = ""
        self._error = ""
        self._checked_at = 0.0                       # wall clock, for the page
        self._next_due = time.monotonic() + max(0.0, first_delay)
        self._status: dict[str, Any] = {}
        self._status_read = -1e9
        self._can_install: bool | None = None
        self._can_install_read = -1e9

    @property
    def directory(self) -> str:
        return self._dir or state_dir()

    # -- looking ------------------------------------------------------------
    def check_now(self) -> dict[str, Any]:
        """Look at GitHub now, on this thread, and return the new snapshot."""
        try:
            latest = self._fetch()
            error = ""
        except UpdateError as exc:
            latest, error = "", str(exc)
        except Exception as exc:                      # pragma: no cover - defensive
            latest, error = "", f"could not check ({exc})"
        with self._lock:
            if latest:
                self._latest = latest
            self._error = error
            self._checked_at = time.time()
            self._next_due = time.monotonic() + (RETRY_INTERVAL if error
                                                 else CHECK_INTERVAL)
        if error:
            # Debug, not warning: a frame with no internet is a normal frame,
            # and the owner asked for no fuss about updates.
            _log.debug("update check: %s", error)
        return self.snapshot(start_check=False)

    def _check_in_background(self) -> None:
        try:
            self.check_now()
        finally:
            with self._lock:
                self._busy = False

    # -- what the page is told ------------------------------------------------
    def snapshot(self, start_check: bool = True) -> dict[str, Any]:
        due = False
        with self._lock:
            if (start_check and self.enabled and not self._busy
                    and time.monotonic() >= self._next_due):
                self._busy = due = True
            latest, error, checked_at = self._latest, self._error, self._checked_at
        if due:
            threading.Thread(target=self._check_in_background,
                             name="picframe3-update-check", daemon=True).start()
        job = job_view(self._job_status(), self.current)
        running = job.get("state") == "running"
        return {
            "enabled": bool(self.enabled),
            "current": self.current,
            "latest": latest if self.enabled else "",
            "available": bool(self.enabled and not running
                              and is_newer(latest, self.current)),
            "checked_at": checked_at if self.enabled else 0.0,
            "error": error if self.enabled else "",
            "can_install": self.can_install(),
            "command": INSTALL_COMMAND,
            "job": job,
        }

    def _job_status(self) -> dict[str, Any]:
        now = time.monotonic()
        if now - self._status_read >= 3.0:
            self._status = read_status(os.path.join(self.directory, STATUS_FILE))
            self._status_read = now
        return self._status

    def forget_status(self) -> None:
        """Read the status file afresh next time (after starting the helper)."""
        self._status_read = -1e9

    def can_install(self) -> bool:
        """Whether the Update button can work on this frame.

        It needs the helper unit (written by ``picframe3 setup``, which every
        update runs, so a frame has it from the first manual update onwards),
        systemd to start it, and a frame that systemd is running -- the helper
        restarts the service, which does nothing for a frame started by hand.
        """
        now = time.monotonic()
        if self._can_install is None or now - self._can_install_read >= 60.0:
            self._can_install = bool(
                os.path.exists(UNIT_FILE)
                and shutil.which("systemctl")
                and (os.environ.get("INVOCATION_ID") or os.environ.get("JOURNAL_STREAM")))
            self._can_install_read = now
        return self._can_install

    # -- installing -------------------------------------------------------------
    def install(self, user: str | None = None) -> None:
        """Start the helper unit and return at once.  Raises UpdateError.

        Minutes on a Pi; the settings page follows along through the status
        file, which the helper writes as it goes.
        """
        if not self.can_install():
            raise UpdateError(
                "this frame cannot update itself yet. Run the update once over "
                "SSH; from then on the button works.")
        name = unit_name(user)
        # ActiveState rather than `is-active`: a oneshot that is still working
        # is "activating", for which `is-active` answers "no".
        try:
            active = subprocess.run(["systemctl", "show", "-p", "ActiveState",
                                     "--value", name], capture_output=True,
                                    text=True, timeout=15)
        except (OSError, subprocess.SubprocessError) as exc:
            raise UpdateError(f"could not ask systemd ({exc})") from exc
        if active.stdout.strip() in ("active", "activating", "reloading"):
            raise UpdateError("an update is already running")
        try:
            result = subprocess.run(["systemctl", "start", "--no-block", name],
                                    capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.SubprocessError) as exc:
            raise UpdateError(f"could not start the update ({exc})") from exc
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip().splitlines()
            hint = detail[-1][:200] if detail else "systemd refused"
            raise UpdateError(
                f"could not start the update: {hint}. Run the update once over "
                f"SSH; it installs the permission this needs.")
        _log.info("update started (%s)", name)
        self.forget_status()
