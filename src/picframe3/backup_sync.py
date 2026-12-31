"""The backup without a stick: one small file a day, through Syncthing.

For a frame whose USB ports are out of reach behind it.  Where Syncthing keeps
the picture folder in step both ways, the pictures are on the computer already,
and all that is missing is what :mod:`picframe3.backup` puts into its daily zip:
the settings, the index and the journal.  So the frame writes that zip into a
folder of its own and has Syncthing send it to a computer.

* **One computer, chosen by the owner**, and not every paired device: the zip
  holds the frame's passwords, and one of the devices may be somebody else's
  phone.
* **A folder of its own, send-only.**  Not inside the picture folder, which
  everybody who shares pictures with the frame can read.
* **It says when it is not the whole story.**  Pictures that Syncthing does not
  carry to the computer are not backed up by this, and the page names them.

It is weaker than a stick in one way: Syncthing keeps both sides the same, so a
picture deleted on the frame is deleted on the computer as well.

Two mistakes are easy to make on the computer, and Syncthing reports neither:
accepting the folder with the path of a folder that is full already, and putting
it inside the folder that is shared with the frame.  See :func:`foreign_items`
and :func:`strays`.
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading
import time
import urllib.parse
from typing import Any

from . import backup, sync
from .config import Config

_log = logging.getLogger(__name__)

OUTBOX = "~/.local/share/picframe3/backup-outbox"
#: Whole files are made here and renamed into the outbox, so that Syncthing
#: never picks up half of one.
WORKSHOP = "~/.local/share/picframe3/backup-work"

#: More than this in the shared folder that the frame did not put there, and it
#: is not an empty folder on the computer.  A few are normal: ``.DS_Store``, or
#: Syncthing's own copy of a file after a conflict.
FOREIGN_MAX = 10
#: How often a frame whose page nobody looks at checks for the two mistakes.
LOOK_EVERY = 3600.0
#: The files reach the frame a little after the folder was accepted.
LOOK_AFTER_ACCEPTING = 90.0

STATE = "backup_sync"
STATE_LAST = "backup_sync_last"

README = """This is the backup of the settings of a picframe3 picture frame ({host}).

There is one file for each of the last days, with the frame's settings and what
it has learned about the pictures. The files contain the frame's passwords, so
please do not share this folder with anybody else, and keep it out of the folder
that you share with the frame: every device that gets your pictures would get the
passwords too.
The pictures are not in here. They are in the folder that Syncthing keeps in step
with the frame.

To get everything back onto a new SD card:

1. Install picframe3 on it and pair it with this computer in Syncthing again.
2. Wait until the pictures are back on the frame.
3. Open Settings, Backup on the frame's web page, click "Restore from a file"
   and choose the newest file from this folder.
"""


def folder_id(frame_id: str) -> str:
    """Different on every frame: two frames may send to the same computer."""
    return f"picframe3-backup-{frame_id[:8]}"


def folder_payload(frame_id: str, me: str, device_id: str) -> dict[str, Any]:
    return {
        "id": folder_id(frame_id),
        "label": "Picture Frame backup",
        "path": os.path.expanduser(OUTBOX),
        "type": "sendonly",
        "devices": [{"deviceID": d} for d in dict.fromkeys((me, device_id)) if d],
        "fsWatcherEnabled": True,
        "rescanIntervalS": 3600,
        "ignorePerms": True,
    }


def ensure_folder(client: sync.Client, frame_id: str, device_id: str) -> None:
    """Have Syncthing send the outbox to that one computer."""
    devices = client.get("/rest/config/devices") or []
    if not any(d.get("deviceID") == device_id for d in devices):
        raise backup.BackupError("The computer that got the backups is not paired with "
                                 "this frame any more. Choose one again.")
    me = (client.get("/rest/system/status") or {}).get("myID", "")
    payload = folder_payload(frame_id, me, device_id)
    where = "/rest/config/folders/" + urllib.parse.quote(payload["id"], safe="")
    folders = client.get("/rest/config/folders") or []
    existing = next((f for f in folders if f.get("id") == payload["id"]), None)
    if existing is None:
        client.post("/rest/config/folders", payload)
    elif any(existing.get(k) != v for k, v in payload.items() if k != "devices") \
            or {d.get("deviceID") for d in existing.get("devices", [])} \
            != {d["deviceID"] for d in payload["devices"]}:
        client.put(where, {**existing, **payload})


def drop_folder(client: sync.Client, frame_id: str) -> None:
    """Stop sending.  The files on both sides stay where they are."""
    wanted = folder_id(frame_id)
    folders = client.get("/rest/config/folders") or []
    if any(f.get("id") == wanted for f in folders):
        client.delete("/rest/config/folders/" + urllib.parse.quote(wanted, safe=""))


def arrival(client: sync.Client, frame_id: str, device_id: str) -> dict[str, Any]:
    """Whether the computer has accepted the folder, and has everything in it."""
    query = urllib.parse.urlencode({"folder": folder_id(frame_id), "device": device_id})
    state = client.get(f"/rest/db/completion?{query}") or {}
    # Syncthing before 1.20 has no remoteState; assume the best there.  A folder
    # that was never accepted is "unknown", and so is one on a computer that has
    # not been seen since the frame started.
    remote = str(state.get("remoteState") or "valid")
    return {"accepted": remote not in ("notSharing", "unknown"),
            "complete": remote == "valid" and int(state.get("needBytes") or 0) == 0
            and float(state.get("completion") or 0) >= 100}


def foreign_items(client: sync.Client, frame_id: str) -> int:
    """How much is in the shared folder that did not come from this frame.

    The frame only sends, so everything beyond its own few files was in the
    folder on the computer before.  Syncthing calls that "100 % complete".  A
    computer that only receives keeps its files to itself, so there the mistake
    cannot be seen from here; it costs a long scan and nothing else.
    """
    query = urllib.parse.urlencode({"folder": folder_id(frame_id)})
    state = client.get(f"/rest/db/status?{query}") or {}

    def count(side: str) -> int:
        return sum(int(state.get(side + kind) or 0) for kind in ("Files", "Directories"))

    return max(0, count("global") - count("local"))


def strays(root: str) -> str:
    """A backup file among the shared pictures, or "".

    It gets there when the folder on the computer is inside the one that is
    shared with the frame.  Hidden folders are Syncthing's own.
    """
    for folder, folders, names in os.walk(root):
        folders[:] = sorted(n for n in folders if not n.startswith("."))
        for name in names:
            if backup.zip_day(name):
                return os.path.join(folder, name)
    return ""


def write_outbox(config: Config, *, now: float | None = None) -> str:
    """Today's zip into the outbox, and only the last few days kept there."""
    stamp = time.time() if now is None else now
    outbox, workshop = os.path.expanduser(OUTBOX), os.path.expanduser(WORKSHOP)
    roots, _network = backup.picture_roots(config)
    named = [{"path": path, "name": os.path.basename(path)} for path in roots]
    try:
        for folder in (outbox, workshop):
            os.makedirs(folder, mode=0o700, exist_ok=True)
        copier = backup._Copier(workshop)
        with backup.pack(config, named, [], stamp) as path:
            copier.copy(path, os.path.join(outbox, backup.zip_name(stamp)))
        _write_readme(copier, workshop, outbox)
        days = sorted((n for n in os.listdir(outbox) if backup.zip_day(n)), reverse=True)
        for name in days[backup.KEEP_DAYS:]:
            os.unlink(os.path.join(outbox, name))
    except OSError as exc:
        raise backup.BackupError(f"The backup could not be written on the SD card "
                                 f"({exc.strerror or exc}).") from exc
    return backup.zip_name(stamp)


def _write_readme(copier: backup._Copier, workshop: str, outbox: str) -> None:
    import socket

    text, target = README.format(host=socket.gethostname()), os.path.join(outbox, "README.txt")
    with contextlib.suppress(OSError), open(target, encoding="utf-8") as fh:
        if fh.read() == text:
            return                    # an unchanged file is not sent again
    draft = os.path.join(workshop, "readme")
    with open(draft, "w", encoding="utf-8") as fh:
        fh.write(text)
    copier.copy(draft, target)


def not_covered(config: Config, devices: list[dict[str, Any]], device_id: str) -> list[str]:
    """Which pictures are *not* on that computer, in sentences for the page."""
    out = []
    synced = os.path.abspath(sync.folder_path(config))
    if config.sync.folder_type == "receiveonly":
        out.append("Syncthing only brings pictures to the frame. Photos that came by mail, "
                   "from guests or from this page are only on the frame.")
    elif config.sync.folder_type == "sendreceive" or config.sync.folder_type == "sendonly":
        chosen = next((d for d in devices if d["device_id"] == device_id), None)
        if chosen is not None and not chosen.get("shares_the_pictures"):
            out.append(f"{chosen['name']} does not share the picture folder with this frame, "
                       "so your pictures are not on it.")
    roots, network = backup.picture_roots(config)
    for path in roots:
        if path != synced and not path.startswith(synced.rstrip("/") + "/"):
            out.append(f"The pictures in {path} are not kept in step by Syncthing, so they "
                       "are not on your computer.")
    out += [f"{path} is on a network drive, so it is not in the backup." for path in network]
    return out


class SyncBackup:
    """The running frame's side: which computer, when, and how it went."""

    def __init__(self, backups: backup.Backups):
        self.backups = backups
        self.app = backups.app
        self.error = ""
        self._not_before = time.monotonic() + backup.SETTLE_SECONDS
        #: The two mistakes on the computer, as last seen.
        self._foreign = 0
        self._stray = ""
        self._accepted = False
        self._look_at = self._not_before
        self._looking: threading.Thread | None = None

    # -- what is known -----------------------------------------------------
    def _state(self) -> dict[str, Any]:
        return self.app.library.get_state(STATE) or {}

    def device(self) -> str:
        return str(self._state().get("device") or "")

    def switched_on(self) -> bool:
        return bool(self.device())

    def last(self) -> dict[str, Any]:
        return self.app.library.get_state(STATE_LAST) or {}

    def _client(self) -> sync.Client:
        return sync.Client()

    def alert(self) -> bool:
        if not self.switched_on():
            return False
        at = self.last().get("at")
        return bool(self.error or self._foreign or self._stray_folder() is not None or (at and time.time() - float(at) > backup.STALE_AFTER))

    def status(self) -> dict[str, Any]:
        """What the page shows; ``needs`` says why the choice is greyed out."""
        config = self.app.config
        out: dict[str, Any] = {
            "on": self.switched_on(), "device": self.device(), "device_name": "",
            "needs": "", "devices": [], "error": self.error, "warnings": [],
            "accepted": True, "complete": False, "connected": False, "last": None,
            "folder_id": "", "foreign": 0, "in_pictures": None,
        }
        last = self.last()
        if last.get("at"):
            out["last"] = {**last, "when": backup.when(last["at"])}
        if not config.sync.enabled:
            out["needs"] = "syncthing"
            return out
        try:
            client = self._client()
            me = (client.get("/rest/system/status") or {}).get("myID", "")
            configuration = client.get("/rest/config") or {}
            pictures = sync._folder_state(client, configuration,
                                          config.sync.folder_id or "picframe3")
            devices = sync._device_states(client, configuration, me, pictures)
        except sync.SyncError:
            out["needs"] = "answer"
            return out
        out["devices"] = [{"device_id": d["device_id"], "name": d["name"],
                           "connected": bool(d.get("connected")),
                           "warnings": not_covered(config, devices, d["device_id"])}
                          for d in devices]
        if not devices:
            out["needs"] = "device"
            return out
        chosen = next((d for d in out["devices"] if d["device_id"] == out["device"]), None)
        if chosen:
            out["device_name"], out["warnings"] = chosen["name"], chosen["warnings"]
            out["connected"] = chosen["connected"]
            out["folder_id"] = folder_id(self.backups.frame_id())
            with contextlib.suppress(sync.SyncError):
                self._look_at_folder(client, out)
            out["foreign"], out["in_pictures"] = self._foreign, self._stray_folder()
        elif out["on"]:
            out["error"] = ("The computer that got the backups is not paired with this frame "
                            "any more. Choose one again.")
        return out

    def _look_at_folder(self, client: sync.Client, out: dict[str, Any]) -> None:
        frame_id = self.backups.frame_id()
        out.update(arrival(client, frame_id, out["device"]))
        # Taken out of Syncthing on the computer: its files stay in the count
        # until the folder is accepted again, but the mistake is undone.
        taken_out = out["connected"] and not out["accepted"]
        found = 0 if taken_out else foreign_items(client, frame_id)
        self._foreign = found if found > FOREIGN_MAX else 0
        if out["accepted"] and not self._accepted:
            self._look_at = min(self._look_at, time.monotonic() + LOOK_AFTER_ACCEPTING)
        self._accepted = out["accepted"]

    def _stray_folder(self) -> str | None:
        """Where among the pictures the backup files are: "" is the top, None nowhere."""
        if not self._stray or not os.path.exists(self._stray):
            return None
        root = os.path.abspath(sync.folder_path(self.app.config))
        folder = os.path.relpath(os.path.dirname(self._stray), root)
        return "" if folder == "." else folder

    # -- doing something ---------------------------------------------------
    def look(self) -> None:
        """Now and then: was one of the two mistakes made on the computer?"""
        if not self.switched_on() or not self.app.config.sync.enabled \
                or time.monotonic() < self._look_at \
                or (self._looking is not None and self._looking.is_alive()):
            return
        self._look_at = time.monotonic() + LOOK_EVERY
        self._looking = threading.Thread(target=self._look, daemon=True,
                                         name="picframe3-backup-look")
        self._looking.start()

    def _look(self) -> None:
        with contextlib.suppress(OSError, AttributeError):
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)
        found = strays(os.path.abspath(sync.folder_path(self.app.config)))
        if found and found != self._stray:
            _log.warning("a backup file with passwords is among the shared pictures: %s", found)
        self._stray = found
        self.status()                     # counts what is in the folder as well

    def due(self) -> bool:
        if not self.switched_on() or not self.app.config.sync.enabled \
                or time.monotonic() < self._not_before:
            return False
        return not 0 <= time.time() - float(self.last().get("at") or 0) < backup.DUE_AFTER

    def use(self, device_id: str) -> None:
        """Send the backups to this computer from now on, starting at once."""
        try:
            device_id = sync.normalise_device_id(device_id)
        except sync.SyncError as exc:
            raise backup.BackupError(f"{str(exc)[:1].upper()}{str(exc)[1:]}.") from exc
        if not self.app.config.sync.enabled:
            raise backup.BackupError("Syncthing is not switched on on this frame.")
        try:
            known = self._client().get("/rest/config/devices") or []
        except sync.SyncError as exc:
            raise backup.BackupError(f"Syncthing does not answer: {exc}") from exc
        if not any(d.get("deviceID") == device_id for d in known):
            raise backup.BackupError("That computer is not paired with this frame.")
        # The id first, so that it is in the first file already: a restored frame
        # then goes on in the same folder on the computer instead of a new one.
        self.backups.frame_id()
        self.app.library.set_state(STATE, {"device": device_id})
        self.start()

    def stop_using(self) -> None:
        self.app.library.set_state(STATE, {"device": ""})
        self.error, self._foreign, self._stray, self._accepted = "", 0, "", False
        try:
            drop_folder(self._client(), self.backups.frame_id())
        except sync.SyncError as exc:
            _log.warning("could not take the backup folder out of Syncthing: %s", exc)

    def start(self) -> None:
        if not self.switched_on():
            raise backup.BackupError("Choose a computer first.")
        self.backups._run("sync", self._work)

    def _work(self) -> None:
        self.error = ""
        try:
            # The file first: Syncthing then finds the folder there already.
            name = write_outbox(self.app.config)
            ensure_folder(self._client(), self.backups.frame_id(), self.device())
        except (backup.BackupError, sync.SyncError) as exc:
            self.error = str(exc)
            self._not_before = time.monotonic() + backup.RETRY_AFTER
            _log.warning("backup through Syncthing: %s", exc)
            return
        self.app.library.set_state(STATE_LAST, {"at": time.time(), "name": name})
        _log.info("backup file %s is ready for Syncthing", name)
