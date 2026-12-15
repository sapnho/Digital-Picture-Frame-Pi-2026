"""Two small files that make a Wi-Fi outage explicable and less likely.

Wi-Fi power saving lets the radio doze, which on the Pi's chip is a known cause
of a link that drops without a word; and Raspberry Pi OS keeps the journal in
memory, so the evidence of such a drop is gone with the power.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from picframe3 import cli, system_files, wizard

PACKAGING = Path(__file__).resolve().parents[1] / "packaging"


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """A machine with NetworkManager, systemd and one wireless interface, and
    every root action recorded instead of performed."""
    nm = tmp_path / "nm"
    run = tmp_path / "run"
    net = tmp_path / "net"
    (net / "wlan0" / "wireless").mkdir(parents=True)
    (net / "eth0").mkdir()
    nm.mkdir()
    run.mkdir()
    monkeypatch.setattr(wizard, "NM_CONF_DIR", str(nm))
    monkeypatch.setattr(wizard, "SYSTEMD_RUN", str(run))
    monkeypatch.setattr(wizard, "NET_CLASS", str(net))
    on_disk: dict[str, str] = {}
    root: list[list[str]] = []
    monkeypatch.setattr(wizard, "_file_has", lambda path, text: on_disk.get(path) == text)

    def write(text, destination, **kw):
        on_disk[destination] = text
        return True

    monkeypatch.setattr(wizard, "write_as_root", write)
    monkeypatch.setattr(wizard, "run_root",
                        lambda command, **kw: root.append(command) or SimpleNamespace(returncode=0))
    return SimpleNamespace(on_disk=on_disk, root=root, nm=nm, run=run)


def test_both_files_are_written_and_take_effect_at_once(machine):
    wizard.install_system_tuning()
    assert "wifi.powersave = 2" in machine.on_disk[wizard.WIFI_POWERSAVE_CONF]
    assert "Storage=persistent" in machine.on_disk[wizard.JOURNAL_CONF]
    assert ["systemctl", "reload", "NetworkManager"] in machine.root
    assert ["systemctl", "restart", "systemd-journald"] in machine.root
    # The radio that is already up is told directly, and only the wireless one.
    assert ["iw", "dev", "wlan0", "set", "power_save", "off"] in machine.root
    assert not any("eth0" in command for command in machine.root)


def test_running_setup_again_asks_for_no_password(machine):
    wizard.install_system_tuning()
    machine.root.clear()
    wizard.install_system_tuning()
    assert machine.root == []


def test_no_networkmanager_means_no_wifi_file(machine):
    machine.nm.rmdir()
    wizard.install_system_tuning()
    assert wizard.WIFI_POWERSAVE_CONF not in machine.on_disk
    assert wizard.JOURNAL_CONF in machine.on_disk


def test_no_systemd_means_no_journal_file(machine):
    machine.run.rmdir()
    wizard.install_system_tuning()
    assert wizard.JOURNAL_CONF not in machine.on_disk
    assert wizard.WIFI_POWERSAVE_CONF in machine.on_disk


def test_a_refused_write_is_a_note_not_a_failure(machine, monkeypatch, capsys):
    monkeypatch.setattr(wizard, "write_as_root", lambda *a, **k: False)
    wizard.install_system_tuning()
    out = capsys.readouterr().out
    assert "Could not write" in out and machine.root == []


def test_the_journal_is_capped_so_it_cannot_fill_the_card():
    text = (PACKAGING / "picframe3-journal.conf").read_text()
    assert "SystemMaxUse=" in text


def test_the_wifi_file_sorts_after_the_one_that_turns_saving_on():
    # Raspberry Pi OS ships default-wifi-powersave-on.conf; ours has to win.
    assert Path(wizard.WIFI_POWERSAVE_CONF).name > "default-wifi-powersave-on.conf"


def test_the_update_helper_carries_both_files():
    listed = {dest for _n, dest, *_ in system_files.FILES}
    assert wizard.WIFI_POWERSAVE_CONF in listed and wizard.JOURNAL_CONF in listed


def test_the_power_rule_allows_a_restart_and_still_not_a_suspend():
    rule = (PACKAGING / "55-picframe3-power.rules").read_text()
    assert "org.freedesktop.login1.reboot" in rule
    assert "suspend" not in rule.split("polkit.addRule", 1)[1]


# -- doctor ----------------------------------------------------------------

def _iw(monkeypatch, output):
    monkeypatch.setattr(subprocess, "run",
                        lambda *a, **k: SimpleNamespace(stdout=output, returncode=0))
    import shutil
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/sbin/iw")


def test_doctor_flags_a_radio_that_is_allowed_to_doze(monkeypatch):
    _iw(monkeypatch, "Power save: on\n")
    good, detail, fix = cli._wifi_powersave("wlan0")
    assert not good and "dozes" in detail and "picframe3 setup" in fix


def test_doctor_passes_a_radio_that_stays_awake(monkeypatch):
    _iw(monkeypatch, "Power save: off\n")
    assert cli._wifi_powersave("wlan0")[0] is True


def test_doctor_does_not_blame_the_frame_when_it_cannot_tell(monkeypatch):
    _iw(monkeypatch, "")
    assert cli._wifi_powersave("wlan0")[0] is True


def test_doctor_notices_a_journal_that_lives_in_memory(monkeypatch):
    import os
    real = os.path.isdir
    monkeypatch.setattr(os.path, "isdir", lambda p: False if p == "/var/log/journal" else real(p))
    good, detail, fix = cli._journal_kept()
    assert not good and "memory" in detail and "picframe3 setup" in fix
    monkeypatch.setattr(os.path, "isdir", lambda p: True if p == "/var/log/journal" else real(p))
    assert cli._journal_kept()[0] is True


@pytest.mark.parametrize("code,good", [(0, True), (1, False), (2, False)])
def test_doctor_asks_polkit_whether_the_restart_is_allowed(monkeypatch, code, good):
    monkeypatch.setattr(cli, "_has", lambda name: True)
    seen = []
    monkeypatch.setattr(subprocess, "run",
                        lambda cmd, **k: seen.append(cmd) or SimpleNamespace(returncode=code))
    assert cli._reboot_permission()[0] is good
    assert "org.freedesktop.login1.reboot" in seen[0]
