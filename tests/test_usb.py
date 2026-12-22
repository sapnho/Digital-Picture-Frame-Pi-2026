"""A USB stick, played while it is plugged in (library.usb_stick, issue #4)."""

import asyncio
import fnmatch
import os
import re
import tomllib
from pathlib import Path

from PIL import Image

from picframe3 import system_files, uischema, usb, wizard
from picframe3.config import Config
from picframe3.library.db import Library
from picframe3.library.playlist import Playlist
from picframe3.library.scanner import Scanner

ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / "packaging"
RULE = "70-picframe3-usb.rules"


def _pictures(folder: Path, names: list[str]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for i, name in enumerate(names):
        Image.new("RGB", (800, 600), (30 * i % 255, 60, 90)).save(folder / name)


# -- the pure part ----------------------------------------------------------------

def test_the_stick_is_added_to_the_folders_once_and_only_when_switched_on():
    assert usb.scan_roots(["~/Pictures"], False) == ["~/Pictures"]
    assert usb.scan_roots(["~/Pictures"], True) == ["~/Pictures", usb.MOUNT_POINT]
    # Set up the fstab way, with /media/usb listed by hand: still one entry.
    assert usb.scan_roots(["~/Pictures", "/media/usb/"], True) == ["~/Pictures", "/media/usb/"]


def test_what_the_slideshow_may_play():
    assert usb.scope(False, True, True) == ("", ())
    assert usb.scope(True, True, True) == ("/media/usb", ())
    # No stick, or a stick without pictures: everything but the stick.
    assert usb.scope(True, False, True) == ("", ("/media/usb",))
    assert usb.scope(True, True, False) == ("", ("/media/usb",))


def test_a_folder_that_merely_exists_is_not_a_stick(tmp_path):
    assert usb.stick_present(str(tmp_path)) is False
    assert usb.stick_present(str(tmp_path / "nowhere")) is False
    assert usb.stick_present("/") is True


def test_is_under_needs_a_whole_folder_name():
    assert usb.is_under("/media/usb/a.jpg", "/media/usb")
    assert not usb.is_under("/media/usb2/a.jpg", "/media/usb")
    assert not usb.is_under("/media/usb", "/media/usb")


# -- the index and the playlist ---------------------------------------------------

def test_the_playlist_can_be_held_to_one_folder_or_kept_out_of_one(library, photo_dir):
    playlist = Playlist(library, persist=False)
    everything = playlist.size
    only = str(photo_dir / "2024")
    assert playlist.set_scope(only, ()) is True
    ids = playlist.selection(limit=100)
    assert ids and all(library.get(i).path.startswith(only + "/") for i in ids)
    assert playlist.size == len(ids)
    assert playlist.set_scope(only, ()) is False, "no change, no refresh"
    playlist.set_scope("", (only,))
    assert playlist.size == everything - len(ids)
    assert all(not library.get(i).path.startswith(only + "/")
               for i in playlist.selection(limit=100))
    # A folder whose name merely starts the same is not inside it.
    playlist.set_scope(str(photo_dir / "202"), ())
    assert playlist.size == 0


def test_a_mounted_stick_forgets_what_is_not_on_it(tmp_path):
    stick = tmp_path / "usb"
    _pictures(stick, ["a.jpg", "b.jpg"])
    library = Library(str(tmp_path / "library.db3"))
    Scanner(library, [str(stick)]).scan()
    assert library.count_under(str(stick)) == 2
    (stick / "a.jpg").unlink()
    assert library.forget_missing_under(str(stick)) == 1
    assert library.count_under(str(stick)) == 1
    library.close()


def test_a_stick_that_is_out_keeps_its_pictures_and_the_rest_is_still_pruned(tmp_path):
    pictures = tmp_path / "pics"
    stick = tmp_path / "usb"
    _pictures(pictures, [f"p{i}.jpg" for i in range(10)])
    _pictures(stick, ["s1.jpg", "s2.jpg"])
    library = Library(str(tmp_path / "library.db3"))
    mounted = {"in": True}
    scanner = Scanner(library, [str(pictures), str(stick)],
                      mounted_roots=[str(stick)], is_mounted=lambda _p: mounted["in"])
    scanner.scan()
    assert library.count() == 12
    # Pulled out: systemd leaves the empty folder behind.  The stick's rows
    # must not look deleted, and a picture really deleted elsewhere still goes.
    mounted["in"] = False
    (pictures / "p0.jpg").unlink()
    result = scanner.scan()
    assert result.missing_roots == [str(stick)]
    assert result.removed == 1
    assert library.count_under(str(stick)) == 2
    library.close()


def test_the_stick_is_not_watched_with_inotify(tmp_path, monkeypatch):
    from picframe3.library import scanner as scanner_module

    seen = {}

    class FakeWatcher:
        def __init__(self, roots, handle, follow_links=False):
            seen["roots"] = list(roots)

        def start(self):
            return True

        def stop(self):
            pass

    monkeypatch.setattr(scanner_module, "InotifyWatcher", FakeWatcher)
    pictures, stick = tmp_path / "pics", tmp_path / "usb"
    pictures.mkdir()
    library = Library(str(tmp_path / "library.db3"))
    scanner = Scanner(library, [str(pictures), str(stick)], mounted_roots=[str(stick)])
    assert scanner.start_watching(lambda _r: None)
    assert seen["roots"] == [str(pictures)]
    scanner.close()
    library.close()


# -- the running frame ------------------------------------------------------------

class _Stick:
    """A frame with a library on disk and a stick that can be plugged in."""

    def __init__(self, tmp_path):
        from picframe3.app import PicFrame

        self.pictures = tmp_path / "pics"
        self.stick = tmp_path / "usb"
        _pictures(self.pictures, [f"home{i}.jpg" for i in range(4)])
        self.stick.mkdir()
        self.plugged = False
        config = Config()
        config.library.picture_folders = [str(self.pictures)]
        config.library.usb_stick = True
        frame = PicFrame(config)
        frame.usb_mount = str(self.stick)
        frame._is_mounted = lambda _p: self.plugged
        frame.library = Library(str(tmp_path / "library.db3"))
        frame.scanner = Scanner(frame.library, frame.picture_roots(),
                                mounted_roots=[frame.usb_mount],
                                is_mounted=frame._is_mounted)
        frame.scanner.scan()
        frame.playlist = Playlist(frame.library, persist=False)
        self.advanced = 0

        async def advance(**_kw):
            self.advanced += 1

        frame._advance = advance
        frame._publish = lambda: None
        frame._apply_usb_scope()
        self.frame = frame

    def playing(self) -> set[str]:
        lib = self.frame.library
        return {os.path.basename(lib.get(i).path)
                for i in self.frame.playlist.selection(limit=100)}

    def check(self) -> None:
        asyncio.run(self.frame._check_usb())

    def close(self) -> None:
        self.frame.scanner.close()
        self.frame.library.close()


def test_plugging_in_a_stick_plays_only_the_stick_and_pulling_it_out_goes_back(tmp_path):
    t = _Stick(tmp_path)
    t.check()
    assert t.playing() == {f"home{i}.jpg" for i in range(4)}
    assert t.advanced == 0

    _pictures(t.stick, ["holiday1.jpg", "holiday2.jpg"])
    t.plugged = True
    t.check()
    assert t.playing() == {"holiday1.jpg", "holiday2.jpg"}
    assert t.advanced == 1, "the stick goes on the wall at once"

    # Pulled out while one of its pictures is on screen.
    t.frame.current = [t.frame.library.by_path(str(t.stick / "holiday1.jpg"))]
    t.plugged = False
    t.check()
    assert t.playing() == {f"home{i}.jpg" for i in range(4)}
    assert t.advanced == 2
    # Its pictures stay in the index for when it comes back.
    assert t.frame.library.count_under(str(t.stick)) == 2
    t.close()


def test_a_different_stick_replaces_the_last_one(tmp_path):
    t = _Stick(tmp_path)
    _pictures(t.stick, ["first.jpg"])
    t.plugged = True
    t.check()
    assert t.playing() == {"first.jpg"}
    t.plugged = False
    t.check()
    # Another stick: different files in the same place.
    (t.stick / "first.jpg").unlink()
    _pictures(t.stick, ["second.jpg"])
    t.plugged = True
    t.check()
    assert t.playing() == {"second.jpg"}
    assert t.frame.library.by_path(str(t.stick / "first.jpg")) is None
    t.close()


def test_a_stick_without_pictures_changes_nothing(tmp_path):
    t = _Stick(tmp_path)
    t.plugged = True
    t.check()
    assert t.playing() == {f"home{i}.jpg" for i in range(4)}
    assert t.advanced == 0
    t.close()


def test_a_stick_that_arrives_during_a_scan_waits_for_it(tmp_path):
    t = _Stick(tmp_path)
    _pictures(t.stick, ["late.jpg"])
    t.plugged = True
    t.frame._scanning = True
    t.check()
    assert t.frame._usb_pending
    assert "late.jpg" not in t.playing()
    t.frame._scanning = False
    t.check()
    assert t.playing() == {"late.jpg"}
    t.close()


def test_with_the_setting_off_a_stick_is_just_another_folder(tmp_path):
    t = _Stick(tmp_path)
    t.frame.config.library.usb_stick = False
    _pictures(t.stick, ["s.jpg"])
    t.plugged = True
    t.check()
    assert t.frame._usb_present is None, "not even looked at"
    assert t.frame.picture_roots() == [str(t.pictures)]
    t.close()


# -- the Pi's half: the udev rule -------------------------------------------------

def test_the_rule_mounts_exfat_and_fat32_at_media_usb_for_the_frames_user():
    text = (PACKAGING / RULE).read_text()
    rendered = system_files.render(RULE, text, "frame", "/x")
    rule = [line for line in rendered.splitlines()
            if line.strip() and not line.startswith("#")]
    assert len(rule) == 1
    line = rule[0]
    assert 'ACTION=="add"' in line and 'SUBSYSTEM=="block"' in line
    assert 'SUBSYSTEMS=="usb"' in line and 'ENV{ID_FS_TYPE}=="exfat|vfat"' in line
    # Not ID_BUS: a stick with a SATA-type controller reports ID_BUS=ata (#4).
    assert "ID_BUS" not in line
    # The kernel takes only numbers for a FAT mount's owner; --owner makes them.
    assert "--owner=frame " in line
    for option in ("nosuid", "nodev", "noexec", "--no-block", "--fsck=no", "--collect"):
        assert option in line
    assert line.endswith('$devnode /media/usb"')
    assert usb.MOUNT_POINT == "/media/usb"
    # The comments still explain the placeholder.
    assert "@USER@" in rendered.split("ACTION==")[0]


def test_setup_and_the_update_helper_write_the_same_rule():
    text = (PACKAGING / RULE).read_text()
    assert wizard._usb_rule("frame") == system_files.render(RULE, text, "frame", "/x")
    listed = {dest for _n, dest, *_ in system_files.FILES}
    assert wizard.USB_RULE in listed


def test_the_rule_ships_inside_the_package():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    included = data["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    assert included[f"packaging/{RULE}"] == f"picframe3/data/{RULE}"


def test_setup_installs_the_rule_and_mounts_a_stick_already_in(monkeypatch):
    written, ran = {}, []
    monkeypatch.setattr(wizard.os.path, "isdir", lambda p: True)
    monkeypatch.setattr(wizard, "write_as_root",
                        lambda text, dest, **_kw: written.setdefault(dest, text) or True)
    monkeypatch.setattr(wizard, "run_root", lambda cmd, **_kw: ran.append(cmd))
    assert wizard.install_usb_rule("frame")
    assert wizard.USB_RULE in written
    assert ["udevadm", "control", "--reload"] in ran
    trigger = next(c for c in ran if "trigger" in c)
    assert "--action=add" in trigger and "--subsystem-match=block" in trigger
    assert "--property-match=ID_FS_TYPE=exfat" in trigger
    assert "--property-match=ID_FS_TYPE=vfat" in trigger
    assert not any("ID_BUS" in part for part in trigger)


def _rule_fires(env: dict[str, str], parent_subsystems: list[str]) -> bool:
    """Whether the rule's match keys hold for one block device, as udev reads them.

    Only the keys the rule uses: ACTION, SUBSYSTEM, SUBSYSTEMS (any parent) and
    ENV{...}, with == and !=, shell patterns and | alternatives.  An unset ENV
    value counts as empty, as in udev.
    """
    text = (PACKAGING / RULE).read_text()
    line = next(x for x in text.splitlines() if x.strip() and not x.startswith("#"))
    keys = re.findall(r'(ACTION|SUBSYSTEMS|SUBSYSTEM|ENV\{(\w+)\})(==|!=)"([^"]*)"', line)
    assert keys, line

    def hit(value: str, pattern: str) -> bool:
        return any(fnmatch.fnmatchcase(value, p) for p in pattern.split("|"))

    for key, env_name, op, pattern in keys:
        if key == "SUBSYSTEMS":
            ok = any(hit(s, pattern) for s in parent_subsystems)
        elif key == "SUBSYSTEM":
            ok = hit("block", pattern)
        elif key == "ACTION":
            ok = hit("add", pattern)
        else:
            ok = hit(env.get(env_name, ""), pattern)
        if (op == "==") != ok:
            return False
    return True


USB_PARENTS = ["block", "scsi", "scsi", "scsi", "usb", "usb", "usb", "pci", "platform"]
SD_PARENTS = ["block", "mmc", "mmc_host", "platform"]
FS = {"ID_FS_USAGE": "filesystem"}


def test_the_rule_mounts_a_stick_that_reports_itself_as_ata():
    # Karin's stick in issue #4: a small USB stick, exFAT, no label, ID_BUS=ata.
    karin = {**FS, "ID_BUS": "ata", "ID_FS_TYPE": "exfat", "ID_MODEL": "SU_BEMOMYRAB_R"}
    assert _rule_fires(karin, USB_PARENTS)
    plain = {**FS, "ID_BUS": "usb", "ID_FS_TYPE": "vfat", "ID_FS_LABEL": "CAMERA"}
    assert _rule_fires(plain, USB_PARENTS)


def test_the_rule_leaves_the_pis_own_disks_and_other_formats_alone():
    # The SD card's boot partition is FAT32 but not on USB.
    assert not _rule_fires({**FS, "ID_FS_TYPE": "vfat", "ID_FS_LABEL": "bootfs"}, SD_PARENTS)
    # A Pi that boots from a USB disk: its boot partition is FAT32 on USB.
    for label in ("bootfs", "boot"):
        boot = {**FS, "ID_BUS": "ata", "ID_FS_TYPE": "vfat", "ID_FS_LABEL": label}
        assert not _rule_fires(boot, USB_PARENTS)
    # Its root partition, and sticks in formats the frame does not mount.
    for fs in ("ext4", "ntfs"):
        assert not _rule_fires({**FS, "ID_FS_TYPE": fs}, USB_PARENTS)
    # The whole disk, with no file system of its own.
    assert not _rule_fires({"ID_PART_TABLE_TYPE": "dos"}, USB_PARENTS)


# -- the setting ------------------------------------------------------------------

def test_the_setting_is_on_the_library_card_off_by_default_and_needs_a_restart():
    assert Config().library.usb_stick is False
    card = next(c for c in uischema.JOBS if c["name"] == "library")
    assert "library.usb_stick" in card["fields"]
    assert uischema.needs_restart("library.usb_stick")
    assert "library.usb_stick" in uischema.NOTES
