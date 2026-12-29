"""The backup on a USB stick, and the way back from it (issue #43)."""

import errno
import json
import os
import sqlite3
import threading
import time
import zipfile
from pathlib import Path

import pytest
import yaml
from PIL import Image

from picframe3 import backup, uischema, usb, wizard
from picframe3.config import Config
from picframe3.library.db import Library
from picframe3.library.scanner import Scanner

DAY = 86400.0


def _picture(path: Path, colour=(90, 60, 30), size=(640, 480)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, colour).save(path)
    return path


class _Frame:
    """One Pi: a home folder with settings, pictures and an index."""

    def __init__(self, home: Path, monkeypatch):
        self.home, self.monkeypatch = home, monkeypatch
        home.mkdir(parents=True, exist_ok=True)
        self.be_home()
        self.pictures = home / "Pictures"
        self.config_path = home / ".config/picframe3/config.yaml"
        self.library = None

    def be_home(self):
        self.monkeypatch.setenv("HOME", str(self.home))

    def config(self) -> Config:
        if not self.config_path.exists():
            config = Config()
            config.source_path = str(self.config_path)
            config.mqtt.password = "geheim"
            config.slideshow.interval = 47.0
            config.save()
        return Config.load(str(self.config_path))

    def scan(self) -> Library:
        config = self.config()
        if self.library is None:
            self.library = Library(config.library.database)
        Scanner(self.library, [str(self.pictures)]).scan()
        return self.library


@pytest.fixture
def frame(tmp_path, monkeypatch):
    frame = _Frame(tmp_path / "home" / "pi", monkeypatch)
    _picture(frame.pictures / "2025 Italy" / "sea.jpg", (10, 90, 200))
    _picture(frame.pictures / "2025 Italy" / "Dinner 12:30.jpg", (200, 90, 10))
    _picture(frame.pictures / "Guests" / "IMG.jpg", (1, 2, 3))
    _picture(frame.pictures / "Guests" / "img.JPG", (9, 8, 7), (800, 600))
    frame.scan()
    yield frame
    if frame.library is not None:
        frame.library.close()


@pytest.fixture
def stick(tmp_path):
    path = tmp_path / "usb"
    path.mkdir()
    return path


def _run(frame, stick, **kw):
    kw.setdefault("is_mounted", lambda _p: True)
    return backup.run_backup(frame.config(), str(stick), "frame-one", **kw)


def _on_stick(stick) -> set[str]:
    base = stick / backup.BACKUP_FOLDER
    return {str(p.relative_to(base)) for p in base.rglob("*") if p.is_file()}


# -- what ends up on the stick ------------------------------------------------------

def test_the_pictures_are_ordinary_files_with_names_a_stick_can_hold(frame, stick):
    result = _run(frame, stick)
    assert (result.pictures, result.copied, result.problem) == (4, 4, "")
    names = _on_stick(stick)
    assert "Pictures/2025 Italy/sea.jpg" in names
    assert "Pictures/2025 Italy/Dinner 12_30.jpg" in names, "no colon on FAT or exFAT"
    # Two names that differ in upper and lower case only are one name there.
    guests = {n.casefold() for n in names if n.startswith("Pictures/Guests/")}
    assert len(guests) == 2
    assert "README.txt" in names and "backup.json" in names
    assert not [n for n in names if "part" in n]


def test_the_zip_holds_the_settings_with_passwords_and_the_index(frame, stick):
    _run(frame, stick)
    base = stick / backup.BACKUP_FOLDER / "Settings"
    (name,) = os.listdir(base)
    assert name == time.strftime("frame-%Y-%m-%d.zip")
    with zipfile.ZipFile(base / name) as bundle:
        config = yaml.safe_load(bundle.read("config.yaml"))
        assert config["mqtt"]["password"] == "geheim"
        assert "library.db3" in bundle.namelist()
        assert json.loads(bundle.read("manifest.json"))["pictures"] == 4


def test_only_new_and_changed_pictures_are_copied_again(frame, stick):
    _run(frame, stick)
    assert _run(frame, stick).copied == 0
    _picture(frame.pictures / "2025 Italy" / "sea.jpg", (0, 0, 0), (700, 500))
    _picture(frame.pictures / "new.jpg")
    assert _run(frame, stick).copied == 2
    copy = stick / backup.BACKUP_FOLDER / "Pictures/2025 Italy/sea.jpg"
    assert Image.open(copy).size == (700, 500), "an edited picture replaces the old one"


def test_the_clocks_changing_does_not_copy_everything_again(frame, stick):
    """FAT keeps local time, so in summer the same file reads an hour off."""
    _run(frame, stick)
    base = stick / backup.BACKUP_FOLDER
    for path in (base / "Pictures").rglob("*.*"):
        moved = path.stat().st_mtime + 3600
        os.utime(path, (moved, moved))
    assert _run(frame, stick).copied == 0
    # Not even when the list on the stick is gone as well.
    for path in (base / "Settings").iterdir():
        path.unlink()
    assert _run(frame, stick).copied == 0


def test_a_picture_removed_on_the_frame_stays_on_the_stick(frame, stick):
    _run(frame, stick)
    gone = frame.pictures / "2025 Italy" / "sea.jpg"
    gone.unlink()
    result = _run(frame, stick)
    assert result.pictures == 3
    old = stick / backup.BACKUP_FOLDER / "Pictures/2025 Italy/sea.jpg"
    assert old.exists()
    # Another picture that takes the name later does not take the old one's place.
    _picture(gone, (255, 255, 255), (320, 200))
    assert _run(frame, stick).copied == 1
    assert Image.open(old).size == (640, 480)
    assert Image.open(old.with_name("sea (2).jpg")).size == (320, 200)
    assert _run(frame, stick).copied == 0


def test_hidden_files_and_the_trash_stay_out(frame, stick):
    _picture(frame.pictures / ".stversions" / "old.jpg")
    _picture(frame.pictures / "Removed" / "gone.jpg")
    config = frame.config()
    config.library.deleted_folder = str(frame.pictures / "Removed")
    result = backup.run_backup(config, str(stick), "x", is_mounted=lambda _p: True)
    assert result.pictures == 4


def test_folders_with_the_same_name_do_not_mix(frame, stick, tmp_path):
    _picture(tmp_path / "disk" / "Pictures" / "sea.jpg")
    _picture(tmp_path / "disk" / "Settings" / "a.jpg")
    config = frame.config()
    config.library.picture_folders = [str(frame.pictures), str(tmp_path / "disk/Pictures"),
                                      str(tmp_path / "disk/Settings"),
                                      str(frame.pictures / "Guests"), str(stick)]
    result = backup.run_backup(config, str(stick), "x", is_mounted=lambda _p: True)
    assert result.pictures == 6, "a folder inside another one is copied once"
    names = _on_stick(stick)
    assert {"Pictures 2/sea.jpg", "Pictures/sea.jpg"} & names
    assert "Settings 2/a.jpg" in names
    before = names
    backup.run_backup(config, str(stick), "x", is_mounted=lambda _p: True)
    assert _on_stick(stick) == before, "the folders keep their names"


def test_a_folder_on_the_network_is_left_out_and_said_so(frame, stick, monkeypatch):
    monkeypatch.setattr(backup, "_mounts", lambda: [("/mnt/nas", "cifs"), ("/", "ext4")])
    config = frame.config()
    config.library.picture_folders.append("/mnt/nas/photos")
    result = backup.run_backup(config, str(stick), "x", is_mounted=lambda _p: True)
    assert result.pictures == 4
    assert "/mnt/nas/photos" in result.notes[0]


def test_an_empty_folder_is_not_taken_for_a_deleted_collection(frame, stick):
    _run(frame, stick)
    frame.pictures.rename(frame.pictures.with_name("elsewhere"))
    result = _run(frame, stick)
    assert result.pictures == 4
    assert "from the last backup are kept" in result.notes[0]


def test_the_last_seven_days_are_kept(frame, stick):
    now = time.time()
    for n in range(10):
        _run(frame, stick, now=now - n * DAY)
    days = backup.list_backups(str(stick))
    assert len(days) == 7
    assert days[0] == time.strftime("frame-%Y-%m-%d.zip", time.localtime(now))


def test_the_second_screen_is_in_it_too(frame, stick, tmp_path):
    config = frame.config()
    second = Config()
    second.library.picture_folders = [str(tmp_path / "other")]
    second.library.database = str(tmp_path / "s2" / "library.db3")
    _picture(tmp_path / "other" / "two.jpg")
    Library(second.library.database).close()
    second.save(str(frame.config_path.with_name("screen2.yaml")))
    result = backup.run_backup(config, str(stick), "x", is_mounted=lambda _p: True)
    assert result.pictures == 5
    with zipfile.ZipFile(stick / backup.BACKUP_FOLDER / "Settings"
                         / backup.list_backups(str(stick))[0]) as bundle:
        assert {"screen2/config.yaml", "screen2/library.db3"} <= set(bundle.namelist())


# -- when it does not go smoothly -----------------------------------------------------

def test_a_full_stick_takes_what_fits_and_says_so(frame, stick, monkeypatch):
    _picture(frame.pictures / "big.png", size=(1500, 1500))
    sizes = sorted(p.stat().st_size for p in frame.pictures.rglob("*.*"))
    monkeypatch.setattr(backup, "_free", lambda _p: backup.SPARE + sizes[-1] - 1)
    result = _run(frame, stick)
    assert result.pictures == 4
    assert result.problem == "The stick is full: 1 file did not fit. Use a bigger one."


def test_a_stick_pulled_out_is_never_written_to_the_card(frame, stick):
    """/media/usb is still there without the stick, as a folder on the card."""
    looks = iter([True] * 9)
    with pytest.raises(backup.BackupError, match="taken out"):
        _run(frame, stick, is_mounted=lambda _p: next(looks, False))
    names = _on_stick(stick)
    assert not [n for n in names if "part" in n], "no half files"
    # The settings went first, and the next run goes on where this one stopped.
    assert backup.list_backups(str(stick))
    copied = len([n for n in names if n.startswith("Pictures/")])
    assert 0 < copied < 4
    assert _run(frame, stick).copied == 4 - copied


def test_errors_are_said_in_plain_words(frame, stick, monkeypatch):
    def broken(*_a, **_k):
        raise OSError(errno.EROFS, "Read-only file system")

    monkeypatch.setattr(backup, "_write_text", broken)
    with pytest.raises(backup.BackupError, match="write-protected"):
        _run(frame, stick)


def test_fat32_cannot_hold_very_large_files(frame, stick, monkeypatch):
    monkeypatch.setattr(backup, "file_system", lambda _p: "vfat")
    monkeypatch.setattr(backup, "FAT_MAX_FILE", (frame.pictures / "Guests/img.JPG").stat().st_size - 1)
    result = _run(frame, stick)
    assert result.pictures < 4
    assert "larger than 4 GB" in result.skipped[0]


def test_a_stick_that_refuses_an_umlaut_gets_a_plainer_name(frame, stick, monkeypatch, tmp_path):
    _picture(frame.pictures / "Käthe.jpg", size=(333, 222))
    real = os.replace

    def replace(source, target):
        if not str(target).isascii():
            raise OSError(errno.EINVAL, "Invalid argument")
        return real(source, target)

    monkeypatch.setattr(backup.os, "replace", replace)
    assert _run(frame, stick).copied == 5
    assert "Pictures/K_the.jpg" in _on_stick(stick)
    assert _run(frame, stick).copied == 0


def test_it_can_be_stopped(frame, stick):
    stop = threading.Event()
    stop.set()
    with pytest.raises(backup.Stopped):
        _run(frame, stick, stop=stop)


# -- bringing it back -----------------------------------------------------------------

@pytest.fixture
def new_card(tmp_path, monkeypatch):
    def make(user="wolfgang") -> _Frame:
        return _Frame(tmp_path / "card2" / "home" / user, monkeypatch)
    return make


def _restore(stick, frame, **kw):
    kw.setdefault("is_mounted", lambda _p: True)
    return backup.restore(str(stick), backup.list_backups(str(stick))[0],
                          str(frame.config_path), **kw)


def test_everything_comes_back_on_a_new_card_with_another_user_name(frame, stick, new_card):
    library = frame.library
    held = library.by_path(str(frame.pictures / "Guests" / "IMG.jpg"))
    library.hold("abc", size=held.size, path=held.path)
    library.mark_held(held.id, "abc")
    library.mark_played(library.by_path(str(frame.pictures / "2025 Italy/sea.jpg")).id)
    library.set_state("playlist_filters", {"subfolder": str(frame.pictures / "Guests")})
    trash = frame.home / ".local/share/picframe3/deleted"
    trash.mkdir(parents=True)
    (trash / "removals.jsonl").write_text(json.dumps(
        {"stored_as": "x.jpg", "original_path": str(frame.pictures / "x.jpg")}) + "\n")
    before = {p.relative_to(frame.pictures): (p.read_bytes(), p.stat().st_mtime_ns)
              for p in frame.pictures.rglob("*.*")}
    _run(frame, stick)

    card = new_card()
    result = _restore(stick, card)
    assert (result.pictures, result.copied, result.notes) == (4, 4, [])
    after = {p.relative_to(card.pictures): (p.read_bytes(), p.stat().st_mtime_ns)
             for p in card.pictures.rglob("*.*")}
    assert after == before, "the original names, contents and times"
    assert not card.config_path.exists(), "the settings wait for the next start"

    assert backup.finish_pending() is True
    config = Config.load(str(card.config_path))
    assert config.mqtt.password == "geheim" and config.slideshow.interval == 47.0
    assert card.config_path.stat().st_mode & 0o777 == 0o600
    back = Library(config.library.database)
    sea = back.by_path(str(card.pictures / "2025 Italy" / "sea.jpg"))
    assert sea.play_count == 1 and sea.folder == str(card.pictures / "2025 Italy")
    assert back.by_path(str(card.pictures / "Guests" / "IMG.jpg")).held
    assert back.get_state("playlist_filters") == {"subfolder": str(card.pictures / "Guests")}
    assert [r.basename for r in back.search("sea")] == ["sea.jpg"]
    scan = Scanner(back, [str(card.pictures)]).scan()
    assert (scan.added, scan.updated, scan.removed) == (0, 0, 0), "nothing to index again"
    back.close()
    journal = (card.home / ".local/share/picframe3/deleted/removals.jsonl").read_text()
    assert json.loads(journal)["original_path"] == str(card.pictures / "x.jpg")
    assert backup.finish_pending() is False, "once"


def test_a_restored_frame_goes_on_with_the_same_stick(frame, stick, new_card):
    _run(frame, stick)
    card = new_card()
    _restore(stick, card)
    backup.finish_pending()
    assert _run(card, stick).copied == 0


def test_a_removed_picture_does_not_come_back(frame, stick, new_card):
    _run(frame, stick)
    (frame.pictures / "2025 Italy" / "sea.jpg").unlink()
    _run(frame, stick)
    card = new_card()
    assert _restore(stick, card).pictures == 3
    assert not (card.pictures / "2025 Italy" / "sea.jpg").exists()


def test_a_restore_never_overwrites_a_picture(frame, stick):
    _run(frame, stick)
    here = _picture(frame.pictures / "2025 Italy" / "sea.jpg", (5, 5, 5), (111, 111))
    (frame.pictures / "Guests" / "IMG.jpg").unlink()
    result = _restore(stick, frame)
    assert result.copied == 1
    assert Image.open(here).size == (111, 111)
    assert "left as they are" in result.notes[0]
    old = frame.config_path.read_text()
    frame.config_path.write_text(old.replace("47.0", "12.0"))
    backup.finish_pending()
    assert Config.load(str(frame.config_path)).slideshow.interval == 47.0
    kept = frame.config_path.with_name("config.yaml.before-restore")
    assert "12.0" in kept.read_text()


def test_the_frames_own_removals_survive_a_restore(frame, stick):
    journal = frame.home / ".local/share/picframe3/deleted/removals.jsonl"
    journal.parent.mkdir(parents=True)
    journal.write_text('{"stored_as": "a"}\n')
    _run(frame, stick)
    journal.write_text('{"stored_as": "a"}\n{"stored_as": "b"}\n')
    _restore(stick, frame)
    backup.finish_pending()
    assert [json.loads(x)["stored_as"] for x in journal.read_text().splitlines()] == ["a", "b"]


def test_an_interrupted_swap_is_finished_at_the_next_start(frame, stick, new_card, monkeypatch):
    _run(frame, stick)
    card = new_card()
    _restore(stick, card)
    real, calls = backup.shutil.copyfile, []

    def once(source, target):
        calls.append(target)
        if len(calls) == 2:
            raise OSError("power cut")
        return real(source, target)

    monkeypatch.setattr(backup.shutil, "copyfile", once)
    with pytest.raises(OSError):
        backup.finish_pending()
    assert backup.finish_pending() is True
    assert card.config().slideshow.interval == 47.0
    assert Library(card.config().library.database).count("1=1") == 4


def test_a_folder_that_cannot_be_made_here_lands_in_pictures(frame, stick, new_card, monkeypatch,
                                                             tmp_path):
    _picture(tmp_path / "disk" / "Holidays" / "a.jpg")
    config = frame.config()
    config.library.picture_folders.append(str(tmp_path / "disk" / "Holidays"))
    config.save()
    _run(frame, stick)
    card = new_card()
    real = os.makedirs

    def makedirs(path, *a, **kw):
        if str(path).startswith(str(tmp_path / "disk")):
            raise PermissionError(errno.EACCES, "no")
        return real(path, *a, **kw)

    monkeypatch.setattr(backup.os, "makedirs", makedirs)
    _restore(stick, card)
    backup.finish_pending()
    assert (card.pictures / "Holidays" / "a.jpg").exists()
    assert str(card.pictures / "Holidays") in Config.load(
        str(card.config_path)).library.picture_folders


def test_a_card_that_is_too_small_is_said_before_anything_is_copied(frame, stick, new_card,
                                                                   monkeypatch):
    _run(frame, stick)
    card = new_card()
    monkeypatch.setattr(backup, "_free", lambda _p: 1000)
    with pytest.raises(backup.BackupError, match="SD card is too small"):
        _restore(stick, card)
    assert not list(card.pictures.rglob("*.jpg"))


def _tamper(stick, **changes):
    """Rewrite the newest zip with other contents."""
    path = stick / backup.BACKUP_FOLDER / "Settings" / backup.list_backups(str(stick))[0]
    with zipfile.ZipFile(path) as bundle:
        data = {n: bundle.read(n) for n in bundle.namelist()}
    data.update({k.replace("_", "."): v for k, v in changes.items()})
    with zipfile.ZipFile(path, "w") as bundle:
        for name, value in data.items():
            bundle.writestr(name, value)


@pytest.mark.parametrize("rel", ["../../evil.jpg", "/etc/evil", "a/../../b.jpg", ""])
def test_a_list_that_points_outside_its_folder_is_refused(frame, stick, new_card, rel):
    _run(frame, stick)
    _tamper(stick, files_json=json.dumps([[0, rel, "Pictures/2025 Italy/sea.jpg", 1, 1]]))
    with pytest.raises(backup.BackupError, match="outside its own folder"):
        _restore(stick, new_card())


def test_damaged_and_newer_backups_are_refused(frame, stick, new_card):
    _run(frame, stick)
    path = stick / backup.BACKUP_FOLDER / "Settings" / backup.list_backups(str(stick))[0]
    whole = path.read_bytes()
    _tamper(stick, manifest_json=json.dumps({"format": 1, "schema": 999, "roots": []}))
    with pytest.raises(backup.BackupError, match="newer picframe3"):
        _restore(stick, new_card())
    path.write_bytes(whole[: len(whole) // 2])
    with pytest.raises(backup.BackupError, match="cannot be read"):
        _restore(stick, new_card())
    assert not (new_card().home / ".local/share/picframe3/restore/plan.json").exists()
    # And a damaged one does not stop the next backup.
    frame.be_home()
    assert _run(frame, stick).pictures == 4


# -- the running frame ------------------------------------------------------------------

@pytest.fixture
def running(frame, stick):
    from picframe3.app import PicFrame

    app = PicFrame(frame.config())
    app.usb_mount = str(stick)
    app.library = frame.library
    plugged = {"in": True}
    app._is_mounted = lambda _p: plugged["in"]
    app.backups._not_before = 0.0
    app.plugged = plugged
    yield app
    app.backups.cancel()


def _wait(backups):
    backups._thread.join(20)
    assert not backups.busy()


def test_the_frame_never_writes_to_a_stick_it_was_not_told_to_use(running, stick):
    running.backups.look()
    assert running.backups._thread is None
    assert os.listdir(stick) == []
    status = running.backups.status()
    assert status["stick"]["kind"] == "new" and status["on"] is False
    with pytest.raises(backup.BackupError, match="not used for this frame"):
        running.backups.start()


def test_one_click_and_then_once_a_day(running, stick):
    backups = running.backups
    backups.use()
    _wait(backups)
    status = backups.status()
    assert status["stick"]["kind"] == "ours" and status["on"] is True
    assert status["last"]["when"] == "today" and status["last"]["pictures"] == 4
    assert backups.alert() is False
    first = backups._thread
    backups.look()
    assert backups._thread is first, "not again on the same day"
    marker = backup.read_marker(str(stick))
    backup.write_marker(str(stick), marker["frame_id"], last_backup=time.time() - DAY)
    backups.look()
    assert backups._thread is not first
    _wait(backups)
    # Out and in again a month later: it starts by itself.
    running.plugged["in"] = False
    backups.look()
    assert backups.status()["stick"]["kind"] == "none"
    second = backups._thread
    backup.write_marker(str(stick), marker["frame_id"], last_backup=time.time() - 30 * DAY)
    running.plugged["in"] = True
    backups.look()
    assert backups._thread is second, "a few seconds to settle"
    backups._not_before = 0.0
    backups.look()
    assert backups._thread is not second
    _wait(backups)


def test_a_clock_that_went_back_does_not_stop_backups(running, stick):
    running.backups.use()
    _wait(running.backups)
    first = running.backups._thread
    marker = backup.read_marker(str(stick))
    backup.write_marker(str(stick), marker["frame_id"], last_backup=time.time() + 9 * DAY)
    running.backups.look()
    assert running.backups._thread is not first
    _wait(running.backups)


def test_switched_off_means_off(running):
    running.backups.use()
    _wait(running.backups)
    running.backups.stop_using()
    first = running.backups._thread
    backup.write_marker(running.usb_mount, running.backups.frame_id(), last_backup=0)
    running.backups.look()
    assert running.backups._thread is first
    assert running.backups.status()["on"] is False


def test_another_frames_backup_is_kept_when_the_stick_is_taken_over(running, stick):
    backup.write_marker(str(stick), "somebody-else", last_backup=1)
    (stick / backup.BACKUP_FOLDER / "Settings").mkdir()
    (stick / backup.BACKUP_FOLDER / "Settings/frame-2026-01-02.zip").write_bytes(b"theirs")
    assert running.backups.status()["stick"]["kind"] == "other"
    running.backups.look()
    assert running.backups._thread is None
    running.backups.use()
    _wait(running.backups)
    kept = stick / f"{backup.BACKUP_FOLDER}-old" / "Settings/frame-2026-01-02.zip"
    assert kept.read_bytes() == b"theirs"
    assert running.backups.status()["stick"]["kind"] == "ours"


def test_a_problem_is_kept_for_the_page_and_tried_again_later(running, monkeypatch):
    monkeypatch.setattr(backup, "run_backup",
                        lambda *a, **k: (_ for _ in ()).throw(backup.BackupError("Full.")))
    running.backups.use()
    _wait(running.backups)
    assert running.backups.status()["error"] == "Full."
    assert running.backups.alert() is True
    first = running.backups._thread
    running.backups.look()
    assert running.backups._thread is first, "not every two seconds"


def test_a_backup_cut_short_goes_on_when_the_stick_is_back(running, frame):
    """Not a day later: the message on the page says it carries on."""
    running.backups.use()
    _wait(running.backups)
    _picture(frame.pictures / "new.jpg")
    looks = iter([True] * 4)
    running._is_mounted = lambda _p: next(looks, False)
    running.backups.start()
    _wait(running.backups)
    assert "carries on" in running.backups._error
    running.backups.look()                     # it is out
    running._is_mounted = lambda _p: True
    running.backups.look()                     # and in again
    assert running.backups._error == ""
    running.backups._not_before = 0.0
    running.backups.look()
    _wait(running.backups)
    assert running.backups.last()["pictures"] == 5


def test_after_a_restore_the_page_goes_by_the_stick(running, stick):
    """The index in a backup was copied before that backup was finished."""
    running.backups.use()
    _wait(running.backups)
    running.library.set_state(backup.STATE_LAST, {"at": time.time() - 3 * DAY, "pictures": 1})
    last = running.backups.status()["last"]
    assert (last["when"], last["pictures"]) == ("today", 4)


def test_no_backup_for_a_long_time_is_said(running):
    running.backups.use()
    _wait(running.backups)
    last = running.library.get_state(backup.STATE_LAST)
    running.library.set_state(backup.STATE_LAST, {**last, "at": time.time() - 40 * DAY})
    running.plugged["in"] = False
    assert running.backups.status()["stale"] is True
    assert running.backups.status()["last"]["when"] == "40 days ago"
    assert running.backups.alert() is True


def test_a_restore_from_the_page_restarts_the_frame(running, frame):
    running.backups.use()
    _wait(running.backups)
    (frame.pictures / "Guests" / "IMG.jpg").unlink()
    asked = []
    running.backups.restart = lambda: asked.append(True)
    running.backups.start_restore(backup.list_backups(running.usb_mount)[0])
    _wait(running.backups)
    assert running.backups._error == "" and asked == [True]
    assert (frame.pictures / "Guests" / "IMG.jpg").exists()
    assert backup.finish_pending() is True


def test_the_second_screen_leaves_backups_to_the_first(running, monkeypatch):
    monkeypatch.setenv("PICFRAME3_SCREEN", "2")
    assert running.backups.status() == {"available": False}
    running.backups.look()
    assert "backup" not in {j["name"] for j in uischema.jobs(running.config)}


def test_a_backup_stick_is_never_played(running, tmp_path, stick):
    """With "Play pictures from a USB stick" on, the copies are not pictures."""
    running.backups.use()
    _wait(running.backups)
    _picture(stick / "party.jpg")
    running.config.library.usb_stick = True
    library = Library(str(tmp_path / "other.db3"))
    Scanner(library, [str(stick)], exclude=running._scan_exclusions()).scan()
    assert [r.basename for r in library.query("SELECT * FROM files")] == ["party.jpg"]
    library.close()


def test_the_frame_starts_even_when_a_restore_cannot_be_finished(monkeypatch):
    from picframe3 import cli

    def broken():
        raise OSError("no")

    monkeypatch.setattr(backup, "finish_pending", broken)
    assert "could not be put in place" in cli._finish_restore()
    monkeypatch.setenv("PICFRAME3_SCREEN", "1")
    assert cli._finish_restore() == ""


# -- the web page -----------------------------------------------------------------------

def test_the_api(running):
    from fastapi.testclient import TestClient

    from picframe3.control.http import HttpServer

    client = TestClient(HttpServer(running, running.config.http).api)
    assert client.get("/api/backup").json()["stick"]["kind"] == "new"
    refused = client.post("/api/backup/start", json={})
    assert refused.status_code == 409
    assert "not used for this frame" in refused.json()["detail"]
    assert client.post("/api/backup/use", json={}).status_code == 200
    _wait(running.backups)
    body = client.get("/api/backup").json()
    assert body["last"]["pictures"] == 4
    assert "geheim" not in json.dumps(body)
    assert client.post("/api/backup/restore", json={"name": "../x"}).status_code == 409
    jobs = {j["name"]: j for j in client.get("/api/config/schema").json()["jobs"]}
    assert jobs["backup"]["alert"] is False and jobs["backup"]["prose"]
    assert client.post("/api/backup/stop", json={}).json()["on"] is False


# -- setup on a new card ------------------------------------------------------------------

def test_setup_offers_the_backup_and_puts_everything_in_place(frame, stick, new_card,
                                                             monkeypatch, capsys):
    _run(frame, stick)
    card = new_card()
    monkeypatch.setattr(backup, "stick_present", lambda *_a: True)
    monkeypatch.setattr(backup.restore, "__kwdefaults__",
                        {**backup.restore.__kwdefaults__, "is_mounted": lambda _p: True})
    monkeypatch.setattr(wizard, "confirm", lambda *_a, **_k: True)
    manifest = wizard.offer_restore("wolfgang", str(card.config_path), mount=str(stick))
    assert manifest["pictures"] == 4
    assert Config.load(str(card.config_path)).slideshow.interval == 47.0
    assert (card.pictures / "2025 Italy" / "Dinner 12:30.jpg").exists()
    said = capsys.readouterr().out
    assert "holds a backup" in said and "are back" in said


def test_setup_without_a_stick_asks_nothing(new_card, monkeypatch):
    card = new_card()
    monkeypatch.setattr(wizard, "usb_disk_plugged_in", lambda: False)
    monkeypatch.setattr(wizard, "confirm", lambda *_a, **_k: pytest.fail("a question"))
    assert wizard.offer_restore("pi", str(card.config_path), mount=str(card.home)) is None


def test_a_stick_that_is_not_mounted_yet_gets_the_rule_first(new_card, monkeypatch):
    """Raspberry Pi OS Lite mounts nothing until setup has installed the rule."""
    card, order = new_card(), []
    monkeypatch.setattr(wizard, "usb_disk_plugged_in", lambda: True)
    monkeypatch.setattr(wizard, "install_usb_rule", lambda _u: order.append("rule"))
    monkeypatch.setattr(wizard.time, "sleep", lambda _s: order.append("wait"))
    monkeypatch.setattr(backup, "stick_present", lambda *_a: order.count("wait") >= 3)
    assert wizard.offer_restore("pi", str(card.config_path), mount=str(card.home)) is None
    assert order == ["rule", "wait", "wait", "wait"]


def test_usb_disks_are_told_from_the_card(tmp_path):
    devices, block = tmp_path / "devices", tmp_path / "block"
    for where in ("platform/mmc0/mmcblk0", "pci0000:00/usb2/2-1/host0/sda"):
        (devices / where).mkdir(parents=True)
    block.mkdir()
    (block / "mmcblk0").symlink_to(devices / "platform/mmc0/mmcblk0")
    assert wizard.usb_disk_plugged_in(str(block)) is False
    (block / "sda").symlink_to(devices / "pci0000:00/usb2/2-1/host0/sda")
    assert wizard.usb_disk_plugged_in(str(block)) is True


# -- small things ---------------------------------------------------------------------------

def test_names_for_fat_and_exfat():
    assert backup.safe_path('a:b/c?.jpg') == "a_b/c_.jpg"
    assert backup.safe_component("Summer. ") == "Summer"
    assert backup.safe_component("CON.jpg") == "_CON.jpg"
    assert backup.safe_component("Käthe – 日本.jpg") == "Käthe – 日本.jpg"
    assert backup.safe_component("bad\udcff.jpg").encode("utf-8")


def test_when_it_was():
    noon = time.mktime((2026, 12, 29, 12, 0, 0, 0, 0, -1))
    assert backup.when(noon - 3600, noon) == "today"
    assert backup.when(noon - 13 * 3600, noon) == "yesterday"
    assert backup.when(noon - 5 * DAY, noon) == "5 days ago"
    assert backup.when(None) == "never"


def test_a_database_in_use_is_copied_whole(tmp_path):
    source = tmp_path / "a.db3"
    conn = sqlite3.connect(source)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE t(x)")
    conn.execute("INSERT INTO t VALUES (1)")
    conn.commit()
    backup._copy_database(str(source), str(tmp_path / "b.db3"))
    assert sqlite3.connect(tmp_path / "b.db3").execute("SELECT x FROM t").fetchall() == [(1,)]
    conn.close()


def test_the_folder_name_is_one_name():
    assert backup.BACKUP_FOLDER == usb.BACKUP_FOLDER == "picframe3-backup"
