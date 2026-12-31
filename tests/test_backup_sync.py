"""The backup through Syncthing, and a restore from a file (issue #43)."""

import json
import os
import time
import zipfile
from pathlib import Path

import pytest
from test_backup import DAY, _Frame, _picture, _wait

from picframe3 import backup, backup_sync, sync
from picframe3.config import Config
from picframe3.library.db import Library

ME = "-".join(["AAAAAAA"] * 8)
MAC = "-".join(["BBBBBBB"] * 8)
PHONE = "-".join(["CCCCCCC"] * 8)


class _Syncthing:
    """Syncthing's API, as far as the frame uses it."""

    def __init__(self):
        self.devices = {ME: "frame", MAC: "MacBook", PHONE: "Grandma"}
        self.folders = {"picframe3-pictures": {
            "id": "picframe3-pictures", "path": "?", "type": "sendreceive",
            "devices": [{"deviceID": ME}, {"deviceID": MAC}]}}
        self.connected = {MAC}
        self.remote, self.need, self.answers = "valid", 0, True
        self.foreign = 0
        self.writes = []

    def __call__(self, *_a, **_k):
        return self

    def __bool__(self):
        return True

    def get(self, path):
        if not self.answers:
            raise sync.SyncError("Syncthing is not answering")
        name = path.split("?")[0].removeprefix("/rest/")
        folders, devices = list(self.folders.values()), [
            {"deviceID": k, "name": v} for k, v in self.devices.items()]
        return {
            "system/status": {"myID": ME}, "config/devices": devices,
            "config/folders": folders,
            "db/status": {"localFiles": 2, "globalFiles": 2 + self.foreign},
            "config": {"devices": devices, "folders": folders},
            "system/connections": {"connections": {d: {"connected": True}
                                                   for d in self.connected}},
            "db/completion": {"remoteState": self.remote, "needBytes": self.need,
                              "completion": 0 if self.need else 100},
        }[name]

    def post(self, path, body):
        assert path == "/rest/config/folders"
        self.writes.append("post")
        self.folders[body["id"]] = body

    def put(self, path, body):
        self.writes.append("put")
        self.folders[path.rpartition("/")[2]] = body

    def delete(self, path):
        self.writes.append("delete")
        del self.folders[path.rpartition("/")[2]]

    @property
    def outbox(self):
        return next(f for k, f in self.folders.items() if "backup" in k)


@pytest.fixture
def frame(tmp_path, monkeypatch):
    frame = _Frame(tmp_path / "home" / "pi", monkeypatch)
    for n in range(3):
        _picture(frame.pictures / f"p{n}.jpg", (n, n, n))
    frame.scan()
    yield frame
    frame.library.close()


@pytest.fixture
def syncthing(monkeypatch):
    fake = _Syncthing()
    monkeypatch.setattr(backup_sync.SyncBackup, "_client", lambda _self: fake)
    return fake


@pytest.fixture
def running(frame, syncthing):
    from picframe3.app import PicFrame

    config = frame.config()
    config.sync.enabled = True
    app = PicFrame(config)
    app.library = frame.library
    app._is_mounted = lambda _p: False
    app.backups.sync._not_before = 0.0
    yield app
    app.backups.cancel()


def _outbox() -> set[str]:
    return set(os.listdir(os.path.expanduser(backup_sync.OUTBOX)))


# -- offered, or greyed out ------------------------------------------------------------

def test_it_is_greyed_out_with_the_reason_until_syncthing_is_there(running, syncthing):
    def needs():
        return running.backups.sync.status()["needs"]

    assert needs() == ""
    syncthing.devices = {ME: "frame"}
    assert needs() == "device"
    syncthing.answers = False
    assert needs() == "answer"
    running.config.sync.enabled = False
    assert needs() == "syncthing"
    with pytest.raises(backup.BackupError, match="not switched on"):
        running.backups.sync.use(MAC)


def test_the_page_can_choose_between_the_paired_devices(running):
    names = [d["name"] for d in running.backups.sync.status()["devices"]]
    assert names == ["MacBook", "Grandma"], "not the frame itself"


# -- what is sent, and to whom ------------------------------------------------------------

def test_one_file_a_day_goes_to_one_computer_only(running, syncthing):
    running.backups.sync.use(MAC)
    _wait(running.backups)
    assert _outbox() == {"README.txt", time.strftime("frame-%Y-%m-%d.zip")}
    folder = syncthing.outbox
    assert folder["type"] == "sendonly"
    assert [d["deviceID"] for d in folder["devices"]] == [ME, MAC], "passwords: not to Grandma"
    status = running.backups.sync.status()
    assert (status["device_name"], status["last"]["when"], status["complete"]) == (
        "MacBook", "today", True)
    first = running.backups._thread
    running.backups.look()
    assert running.backups._thread is first, "once a day"
    running.library.set_state(backup_sync.STATE_LAST, {"at": time.time() - DAY})
    running.backups.look()
    _wait(running.backups)
    assert running.backups._thread is not first
    assert syncthing.writes == ["post"], "the folder is left alone when nothing changed"


def test_the_outbox_is_not_inside_the_pictures(running):
    """Everybody who shares pictures with the frame can read that folder."""
    outbox = os.path.expanduser(backup_sync.OUTBOX)
    assert not outbox.startswith(sync.folder_path(running.config))
    running.backups.sync.use(MAC)
    _wait(running.backups)
    assert os.stat(outbox).st_mode & 0o777 == 0o700


def test_the_frames_id_is_in_the_first_file_already(running):
    """Or a restored frame would open a second folder on the computer."""
    running.backups.sync.use(MAC)
    _wait(running.backups)
    outbox = Path(os.path.expanduser(backup_sync.OUTBOX))
    with zipfile.ZipFile(outbox / time.strftime("frame-%Y-%m-%d.zip")) as bundle:
        bundle.extract("library.db3", outbox.parent / "x")
    copy = Library(str(outbox.parent / "x" / "library.db3"))
    assert copy.get_state(backup.STATE_FRAME)["id"] == running.backups.frame_id()
    assert copy.get_state(backup_sync.STATE)["device"] == MAC
    copy.close()


def test_another_computer_takes_over_and_stopping_stops(running, syncthing):
    running.backups.sync.use(MAC)
    _wait(running.backups)
    running.backups.sync.use(PHONE.lower())
    _wait(running.backups)
    assert [d["deviceID"] for d in syncthing.outbox["devices"]] == [ME, PHONE]
    running.backups.sync.stop_using()
    assert [k for k in syncthing.folders if "backup" in k] == []
    assert running.backups.sync.switched_on() is False
    assert "README.txt" in _outbox(), "the files stay"


def test_the_last_seven_days_are_kept(frame):
    now = time.time()
    for n in range(9, -1, -1):
        backup_sync.write_outbox(frame.config(), now=now - n * DAY)
    days = {n for n in _outbox() if n.endswith(".zip")}
    assert len(days) == 7 and backup.zip_name(now) in days
    assert not os.listdir(os.path.expanduser(backup_sync.WORKSHOP)) or \
        os.listdir(os.path.expanduser(backup_sync.WORKSHOP)) == ["readme"]


def test_two_frames_do_not_share_a_folder_on_the_computer():
    assert backup_sync.folder_id("a" * 32) != backup_sync.folder_id("b" * 32)


# -- honest about what is missing -----------------------------------------------------------

def test_pictures_that_syncthing_does_not_carry_are_named(running, tmp_path):
    def said(device=MAC):
        return " ".join(next(d for d in running.backups.sync.status()["devices"]
                             if d["device_id"] == device)["warnings"])

    assert said() == ""
    assert "Grandma does not share the picture folder" in said(PHONE)
    running.config.library.picture_folders.append(str(tmp_path / "disk"))
    assert str(tmp_path / "disk") in said()
    running.config.sync.folder_type = "receiveonly"
    assert "only on the frame" in said()


def test_the_step_on_the_computer_is_asked_for(running, syncthing):
    running.backups.sync.use(MAC)
    _wait(running.backups)
    syncthing.remote = "unknown"
    status = running.backups.sync.status()
    assert (status["accepted"], status["connected"], status["complete"]) == (False, True, False)
    syncthing.remote, syncthing.need = "valid", 500
    status = running.backups.sync.status()
    assert (status["accepted"], status["complete"]) == (True, False)


def _look(app) -> dict:
    app.backups.sync._look_at = 0.0
    app.backups.look()
    app.backups.sync._looking.join(5)
    return app.backups.sync.status()


def test_a_folder_that_was_full_already_is_said(running, syncthing):
    """Accepted with ~/Pictures: 1.4 TB were scanned, and Syncthing said 100 %."""
    running.backups.sync.use(MAC)
    _wait(running.backups)
    syncthing.foreign = 3
    assert _look(running)["foreign"] == 0, "a .DS_Store is not a mistake"
    assert running.backups.alert() is False
    syncthing.foreign = 90_000
    status = _look(running)
    assert (status["foreign"], status["complete"]) == (90_000, True)
    assert running.backups.alert() is True
    syncthing.connected.clear()
    syncthing.remote = "unknown"
    assert running.backups.sync.status()["foreign"] == 90_000, "switched off is not put right"


def test_taking_the_folder_out_on_the_computer_ends_the_warning(running, syncthing):
    """Syncthing keeps counting the files until the folder is accepted again."""
    running.backups.sync.use(MAC)
    _wait(running.backups)
    syncthing.foreign = 90_000
    assert _look(running)["foreign"]
    syncthing.remote = "notSharing"
    status = running.backups.sync.status()
    assert (status["foreign"], status["accepted"]) == (0, False), "the steps are shown again"
    assert status["folder_id"] == syncthing.outbox["id"]
    assert running.backups.alert() is False


@pytest.mark.parametrize("folder", ["", "Backups/frame"])
def test_backup_files_among_the_shared_pictures_are_found(running, frame, folder):
    """They hold passwords, and every device that gets the pictures gets them."""
    running.backups.sync.use(MAC)
    _wait(running.backups)
    hidden = frame.pictures / ".stversions"
    hidden.mkdir()
    (hidden / "frame-2026-12-30.zip").write_bytes(b"x")
    assert _look(running)["in_pictures"] is None, "Syncthing's own copy goes away by itself"
    (frame.pictures / folder).mkdir(parents=True, exist_ok=True)
    stray = frame.pictures / folder / "frame-2026-12-31.zip"
    stray.write_bytes(b"x")
    assert _look(running)["in_pictures"] == folder
    assert running.backups.alert() is True
    stray.unlink()
    assert running.backups.sync.status()["in_pictures"] is None, "at once, not in an hour"
    assert running.backups.alert() is False


def test_the_look_is_not_repeated_every_few_seconds(running, syncthing):
    running.backups.sync.look()
    assert running.backups.sync._looking is None, "not when nothing is sent"
    running.backups.sync.use(MAC)
    _wait(running.backups)
    _look(running)
    first = running.backups.sync._looking
    running.backups.look()
    assert running.backups.sync._looking is first
    running.backups.sync._accepted = False
    running.backups.sync.status()
    soon = running.backups.sync._look_at - time.monotonic()
    assert soon <= backup_sync.LOOK_AFTER_ACCEPTING, "but soon after it was accepted"


def test_a_computer_that_is_not_paired_any_more_is_said(running, syncthing):
    running.backups.sync.use(MAC)
    _wait(running.backups)
    del syncthing.devices[MAC]
    assert "not paired" in running.backups.sync.status()["error"]
    running.library.set_state(backup_sync.STATE_LAST, {"at": time.time() - DAY})
    running.backups.look()
    _wait(running.backups)
    assert running.backups.alert() is True
    first = running.backups._thread
    running.backups.look()
    assert running.backups._thread is first, "not every two seconds"


@pytest.mark.parametrize("device", ["", "nonsense", "-".join(["DDDDDDD"] * 8), ME[:-1]])
def test_only_a_paired_device_can_be_chosen(running, device):
    with pytest.raises(backup.BackupError):
        running.backups.sync.use(device)


# -- back again, from a file ------------------------------------------------------------------

@pytest.fixture
def client(running):
    from fastapi.testclient import TestClient

    from picframe3.control.http import HttpServer

    return TestClient(HttpServer(running, running.config.http).api)


def _file(frame) -> bytes:
    name = backup_sync.write_outbox(frame.config())
    return Path(os.path.expanduser(backup_sync.OUTBOX), name).read_bytes()


def _uploads(frame):
    return list((frame.home / ".local/share/picframe3").glob("upload-*"))


def test_a_file_brings_the_settings_back(running, frame, client):
    data = _file(frame)
    text = frame.config_path.read_text()
    frame.config_path.write_text(text.replace("47.0", "12.0"))
    said = client.put("/api/backup/file", content=data).json()["file"]
    assert (said["pictures"], said["here"]) == (3, 3)
    assert "path" not in said and "geheim" not in json.dumps(said)
    assert "12.0" in frame.config_path.read_text(), "nothing happens before the second click"
    asked = []
    running.backups.restart = lambda: asked.append(True)
    assert client.post("/api/backup/file/restore").status_code == 200
    _wait(running.backups)
    assert asked == [True] and running.backups._error == ""
    assert _uploads(frame) == []
    backup.finish_pending()
    assert Config.load(str(frame.config_path)).slideshow.interval == 47.0


def test_it_says_when_the_pictures_are_not_back_yet(frame, client):
    data = _file(frame)
    (frame.pictures / "p0.jpg").unlink()
    said = client.put("/api/backup/file", content=data).json()["file"]
    assert (said["pictures"], said["here"]) == (3, 2)
    assert client.post("/api/backup/file/drop").json()["file"] is None
    assert _uploads(frame) == []
    assert client.post("/api/backup/file/restore").status_code == 409


def test_a_file_nobody_decided_on_is_gone_after_a_restart(running, frame, client):
    client.put("/api/backup/file", content=_file(frame))
    assert len(_uploads(frame)) == 1
    running.backups._file = None               # a new process knows nothing of it
    running.backups._present = None
    running.backups.look()
    assert _uploads(frame) == []


def test_a_file_from_a_stick_works_as_well(running, frame, client, tmp_path):
    stick = tmp_path / "usb"
    stick.mkdir()
    backup.run_backup(frame.config(), str(stick), "x", is_mounted=lambda _p: True)
    path = stick / backup.BACKUP_FOLDER / "Settings" / backup.list_backups(str(stick))[0]
    assert client.put("/api/backup/file", content=path.read_bytes()).json()["file"]["here"] == 3


@pytest.mark.parametrize("data", [b"", b"no zip", b"PK\x03\x04" + b"x" * 500])
def test_other_files_are_refused(frame, client, data):
    answer = client.put("/api/backup/file", content=data)
    assert answer.status_code == 409 and "upload-" not in answer.json()["detail"]
    assert _uploads(frame) == []


def test_half_a_file_is_refused(frame, client):
    data = _file(frame)
    assert client.put("/api/backup/file", content=data[: len(data) // 2]).status_code == 409
    assert _uploads(frame) == []


def test_a_file_cannot_make_the_frame_write_somewhere_else(running, frame, client, tmp_path):
    """Anything on the network can send one, so its folders are checked like the page's."""
    import yaml

    data = tmp_path / "evil.zip"
    data.write_bytes(_file(frame))
    with zipfile.ZipFile(data) as bundle:
        inside = {n: bundle.read(n) for n in bundle.namelist()}
    config = yaml.safe_load(inside["config.yaml"])
    config["library"]["database"] = "/etc/cron.d/evil"
    config["library"]["deleted_folder"] = str(frame.home / ".ssh")
    config["slideshow"]["interval"] = 33.0
    inside["config.yaml"] = yaml.safe_dump(config)
    with zipfile.ZipFile(data, "w") as bundle:
        for name, value in inside.items():
            bundle.writestr(name, value)
    assert client.put("/api/backup/file", content=data.read_bytes()).status_code == 200
    running.backups.restart = lambda: None
    client.post("/api/backup/file/restore")
    _wait(running.backups)
    plan = json.loads((frame.home / ".local/share/picframe3/restore/plan.json").read_text())
    assert all(p["to"].startswith(str(frame.home) + "/") and "/.ssh" not in p["to"]
               for p in plan)
    backup.finish_pending()
    restored = Config.load(str(frame.config_path))
    assert restored.slideshow.interval == 33.0
    assert restored.library.database == running.config.library.database


def test_the_sync_part_of_the_api(client, syncthing, running):
    assert client.get("/api/backup").json()["sync"]["needs"] == ""
    assert client.post("/api/backup/sync/start", json={}).status_code == 409
    assert client.post("/api/backup/sync/use", json={"device_id": MAC}).status_code == 200
    _wait(running.backups)
    body = client.get("/api/backup").json()
    assert body["sync"]["on"] is True and body["on"] is False
    assert client.post("/api/backup/sync/stop", json={}).json()["sync"]["on"] is False
