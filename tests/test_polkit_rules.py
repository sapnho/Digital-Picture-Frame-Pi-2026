"""Seeing polkit rules that the frame's own user is not allowed to see (issue #7).

Debian's polkitd makes /etc/polkit-1/rules.d root:polkitd 0750. Doctor runs as
the frame's user, so os.path.exists() said False for rules that were there,
and doctor reported "polkit rule missing" however often setup wrote them.
"""

from __future__ import annotations

import errno
import os
import subprocess
from types import SimpleNamespace

import pytest

from picframe3 import cli, wizard

RULES = "/etc/polkit-1/rules.d/"


@pytest.fixture
def closed_rules_folder(monkeypatch):
    """stat() inside rules.d is refused, as it is for a non-root user on Trixie."""
    real_stat = os.stat

    def stat(path, *args, **kwargs):
        if str(path).startswith(RULES):
            raise PermissionError(errno.EACCES, "Permission denied", str(path))
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)


def _root_says(monkeypatch, answer, calls=None):
    def run(command, **kwargs):
        if calls is not None:
            calls.append(command)
        return SimpleNamespace(stdout=answer, returncode=0 if answer else 1)

    monkeypatch.setattr(wizard.subprocess, "run", run)


def test_a_rule_in_an_open_folder_is_seen_directly(tmp_path):
    rule = tmp_path / "55-picframe3-power.rules"
    assert wizard.rule_on_disk(str(rule)) is False
    rule.write_text("// rule\n")
    assert wizard.rule_on_disk(str(rule)) is True


def test_a_closed_folder_is_looked_into_as_root_without_a_password(
        closed_rules_folder, monkeypatch):
    calls = []
    _root_says(monkeypatch, "present\n", calls)
    assert wizard.rule_on_disk(wizard.POWER_POLKIT_RULE) is True
    assert calls[0][:2] == ["sudo", "-n"]
    assert calls[0][-1] == wizard.POWER_POLKIT_RULE

    _root_says(monkeypatch, "absent\n")
    assert wizard.rule_on_disk(wizard.POWER_POLKIT_RULE) is False


def test_nobody_can_tell_when_sudo_wants_a_password(closed_rules_folder, monkeypatch):
    _root_says(monkeypatch, "")               # sudo -n refused: nothing printed
    assert wizard.rule_on_disk(wizard.POWER_POLKIT_RULE) is None

    def broken(*a, **k):
        raise subprocess.TimeoutExpired("sudo", 10)

    monkeypatch.setattr(wizard.subprocess, "run", broken)
    assert wizard.rule_on_disk(wizard.POWER_POLKIT_RULE) is None


def test_doctor_ticks_rules_that_are_there_behind_a_closed_folder(
        closed_rules_folder, monkeypatch):
    """The report in issue #7, after 3.16.0: setup wrote them, doctor said missing."""
    _root_says(monkeypatch, "present\n")
    monkeypatch.setattr(cli, "_polkit_knows", lambda action: True)

    assert cli._power_off_permission()[0] is True
    assert cli._repair_permission()[0] is True


def test_doctor_still_reports_a_rule_that_really_is_missing(
        closed_rules_folder, monkeypatch):
    _root_says(monkeypatch, "absent\n")
    monkeypatch.setattr(cli, "_polkit_knows", lambda action: True)

    good, detail, fix = cli._power_off_permission()
    assert not good and detail == "polkit rule missing" and "picframe3 setup" in fix
    good, detail, fix = cli._repair_permission()
    assert not good and detail == "polkit rule missing"


def test_doctor_asks_polkit_when_it_cannot_read_the_rules(closed_rules_folder, monkeypatch):
    """The ticks that were red on a frame whose rules were fine (3.30.1)."""
    _root_says(monkeypatch, "")
    monkeypatch.setattr(cli, "_polkit_knows", lambda action: True)
    seen = []
    monkeypatch.setattr(cli, "_polkit_allows", lambda action: seen.append(action) or True)
    assert cli._power_off_permission() == (True, "polkit allows it", "")
    assert cli._repair_permission() == (True, "polkit allows it", "")
    assert seen == ["org.freedesktop.login1.power-off",
                    "org.freedesktop.NetworkManager.network-control"]
    monkeypatch.setattr(cli, "_polkit_allows", lambda action: False)
    good, detail, fix = cli._repair_permission()
    assert not good and detail == "polkit would refuse" and "picframe3 setup" in fix


@pytest.mark.parametrize("code,answer", [(0, True), (1, False), (2, False), (3, False),
                                         (127, None)])
def test_polkit_allows_maps_the_exit_code(monkeypatch, code, answer):
    monkeypatch.setattr(cli, "_has", lambda name: True)
    monkeypatch.setattr(subprocess, "run",
                        lambda cmd, **k: SimpleNamespace(returncode=code))
    assert cli._polkit_allows("org.example.action") is answer


def test_polkit_allows_is_none_without_pkcheck(monkeypatch):
    monkeypatch.setattr(cli, "_has", lambda name: False)
    assert cli._polkit_allows("org.example.action") is None


def test_doctor_says_how_to_look_when_it_cannot(closed_rules_folder, monkeypatch):
    _root_says(monkeypatch, "")
    monkeypatch.setattr(cli, "_polkit_knows", lambda action: True)
    monkeypatch.setattr(cli, "_polkit_allows", lambda action: None)

    good, detail, fix = cli._power_off_permission()
    assert not good
    assert "only root" in detail and "sudo ls /etc/polkit-1/rules.d" in fix


def test_setup_does_not_rewrite_rules_root_can_see(closed_rules_folder, monkeypatch):
    _root_says(monkeypatch, "present\n")
    written = []
    monkeypatch.setattr(wizard, "install_network_rule", lambda user: written.append("net"))
    monkeypatch.setattr(wizard, "install_power_rule", lambda user: written.append("power"))

    wizard.restore_missing_rules("pi")
    assert written == []


def test_setup_writes_rules_again_when_nobody_can_tell(closed_rules_folder, monkeypatch):
    _root_says(monkeypatch, "")
    written = []
    monkeypatch.setattr(wizard, "install_network_rule", lambda user: written.append("net"))
    monkeypatch.setattr(wizard, "install_power_rule", lambda user: written.append("power"))

    wizard.restore_missing_rules("pi")
    assert written == ["net", "power"]
