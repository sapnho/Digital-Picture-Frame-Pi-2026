"""Looking for a newer picframe3, and the Update button behind it.

The look is quiet on purpose (a note beside the version on the settings page,
never a notification), and the button hands the work to a helper outside the
frame that keeps a copy of the old version and puts it back if the new one
does not come up.  Both halves are pinned down here, the helper by running it
for real against a fake frame.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from picframe3 import updates
from picframe3.config import Config
from picframe3.events import State
from picframe3.updates import UpdateCheck, UpdateError, is_newer, job_view, parse_version

ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / "packaging"


# -- versions ----------------------------------------------------------------

def test_versions_are_compared_as_numbers_not_text():
    assert parse_version("3.17.0") == (3, 17, 0)
    assert is_newer("3.18.0", "3.17.0")
    assert is_newer("3.10.0", "3.9.9"), "10 is more than 9, though '1' < '9'"
    assert is_newer("4", "3.99.1")
    assert not is_newer("3.17.0", "3.17.0")
    assert not is_newer("3.16.4", "3.17.0")
    assert not is_newer("3.17", "3.17.0"), "a missing part counts as 0"


def test_an_unreadable_version_never_says_update():
    assert not is_newer("", "3.17.0")
    assert not is_newer("main", "3.17.0")
    assert not is_newer("3.18.0", "")


def test_the_version_is_read_from_the_projects_own_file(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "picframe3"\nversion = "3.18.2"\n')
    url = (tmp_path / "pyproject.toml").as_uri()
    assert updates.fetch_latest(url=url) == "3.18.2"


def test_a_file_without_a_version_or_no_network_is_an_error(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "picframe3"\n')
    with pytest.raises(UpdateError):
        updates.fetch_latest(url=(tmp_path / "pyproject.toml").as_uri())
    with pytest.raises(UpdateError):
        updates.fetch_latest(url=(tmp_path / "absent.toml").as_uri())


def test_the_url_is_the_main_branch_the_installer_installs():
    assert updates.LATEST_URL.endswith("/main/pyproject.toml")
    assert updates.INSTALL_COMMAND in (ROOT / "README.md").read_text()


# -- the check -----------------------------------------------------------------

def _wait_for(check, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return False


def test_a_newer_version_is_noticed_on_a_background_thread(tmp_path):
    calls = []

    def fetch():
        calls.append(1)
        return "3.18.0"

    check = UpdateCheck(current="3.17.0", fetch=fetch, directory=str(tmp_path),
                        first_delay=0)
    first = check.snapshot()
    assert first["available"] is False, "the snapshot itself never waits for GitHub"
    assert _wait_for(lambda: check.snapshot(start_check=False)["available"])
    snap = check.snapshot()
    assert snap["latest"] == "3.18.0" and snap["current"] == "3.17.0"
    assert snap["checked_at"] > 0 and snap["error"] == ""
    assert len(calls) == 1, "once a day, not on every snapshot"
    assert snap["command"] == updates.INSTALL_COMMAND


def test_the_first_look_waits_for_the_network_to_come_up(tmp_path):
    check = UpdateCheck(current="3.17.0", directory=str(tmp_path),
                        fetch=lambda: pytest.fail("looked straight away"))
    check.snapshot()
    time.sleep(0.1)


def test_switched_off_means_github_is_never_asked(tmp_path):
    check = UpdateCheck(enabled=False, current="3.17.0", directory=str(tmp_path),
                        fetch=lambda: pytest.fail("looked although switched off"),
                        first_delay=0)
    snap = check.snapshot()
    time.sleep(0.1)
    assert snap["enabled"] is False and snap["available"] is False


def test_no_network_is_quiet_and_tried_again_sooner(tmp_path):
    def offline():
        raise UpdateError("could not reach GitHub")

    check = UpdateCheck(current="3.17.0", fetch=offline, directory=str(tmp_path),
                        first_delay=0)
    snap = check.check_now()
    assert snap["available"] is False
    assert "GitHub" in snap["error"]
    wait = check._next_due - time.monotonic()
    assert wait <= updates.RETRY_INTERVAL + 1 < updates.CHECK_INTERVAL


def test_the_same_version_is_not_an_update(tmp_path):
    check = UpdateCheck(current="3.18.0", fetch=lambda: "3.18.0",
                        directory=str(tmp_path), first_delay=0)
    assert check.check_now()["available"] is False


def test_the_setting_is_live():
    from picframe3.settings import ConfigApplier

    class Frame:
        def __init__(self):
            self.config = Config()
            self.updates = UpdateCheck(current="3.17.0")

        def mark_dirty(self):
            pass

    frame = Frame()
    frame.config.set("updates.check", False)
    ConfigApplier(frame).apply("updates.check")
    assert frame.updates.enabled is False


# -- the helper's status, as the page sees it ------------------------------------

def _status(tmp_path, **fields):
    (tmp_path / updates.STATUS_FILE).write_text(json.dumps(fields))


def test_an_update_in_progress_hides_the_offer(tmp_path):
    now = time.time()
    _status(tmp_path, state="running", started=now, updated=now, **{"from": "3.17.0"},
            message="Installing the new version")
    check = UpdateCheck(current="3.17.0", fetch=lambda: "3.18.0",
                        directory=str(tmp_path), first_delay=0)
    snap = check.check_now()
    assert snap["job"]["state"] == "running"
    assert snap["available"] is False, "no second Update button while one runs"


def test_a_finished_update_is_news_for_a_while_and_then_not():
    now = time.time()
    done = {"state": "done", "from": "3.17.0", "to": "3.18.0", "updated": now - 3600}
    assert job_view(done, "3.18.0", now)["to"] == "3.18.0"
    assert job_view(done, "3.18.0", now + updates.SHOW_DONE_FOR) == {}
    failed = {"state": "failed", "from": "3.17.0", "updated": now, "message": "x"}
    assert job_view(failed, "3.17.0", now + 3 * 86400)["state"] == "failed"
    assert job_view(failed, "3.17.0", now + updates.SHOW_FAILED_FOR + 1) == {}
    assert job_view({}, "3.17.0") == {}


def test_a_helper_cut_off_by_a_power_cut_is_not_running_for_ever():
    now = time.time()
    stuck = {"state": "running", "from": "3.17.0", "updated": now - updates.STALE_AFTER - 5}
    view = job_view(stuck, "3.17.0", now)
    assert view["state"] == "failed"
    assert "interrupted" in view["message"]


def test_the_frame_says_which_version_is_running_and_as_which_process(tmp_path):
    updates.mark_running("3.18.0", pid=4242, directory=str(tmp_path))
    assert (tmp_path / updates.READY_FILE).read_text() == "3.18.0 4242\n"


# -- starting the helper ------------------------------------------------------------

class _Run:
    """Stands in for subprocess.run: answers systemctl and records the calls."""

    def __init__(self, active_state="inactive", start_code=0, start_err=""):
        self.calls = []
        self.active_state = active_state
        self.start_code = start_code
        self.start_err = start_err

    def __call__(self, cmd, **kwargs):
        self.calls.append(cmd)
        if cmd[:2] == ["systemctl", "show"]:
            return subprocess.CompletedProcess(cmd, 0, self.active_state + "\n", "")
        if cmd[:2] == ["systemctl", "start"]:
            return subprocess.CompletedProcess(cmd, self.start_code, "", self.start_err)
        raise AssertionError(cmd)


def _installable(monkeypatch, tmp_path, run):
    check = UpdateCheck(current="3.17.0", directory=str(tmp_path))
    monkeypatch.setattr(check, "can_install", lambda: True)
    monkeypatch.setattr(updates.subprocess, "run", run)
    return check


def test_the_button_starts_the_helper_unit_and_returns(monkeypatch, tmp_path):
    run = _Run()
    _installable(monkeypatch, tmp_path, run).install(user="pi")
    assert ["systemctl", "start", "--no-block", "picframe3-update@pi.service"] in run.calls


def test_a_second_press_while_updating_is_refused(monkeypatch, tmp_path):
    run = _Run(active_state="activating")
    with pytest.raises(UpdateError, match="already running"):
        _installable(monkeypatch, tmp_path, run).install(user="pi")
    assert not any(c[:2] == ["systemctl", "start"] for c in run.calls)


def test_a_missing_permission_says_what_to_do(monkeypatch, tmp_path):
    run = _Run(start_code=1, start_err="Access denied")
    with pytest.raises(UpdateError, match="Access denied.*SSH"):
        _installable(monkeypatch, tmp_path, run).install(user="pi")


def test_a_frame_without_the_helper_offers_the_command_instead(monkeypatch, tmp_path):
    monkeypatch.setattr(updates, "UNIT_FILE", str(tmp_path / "absent.service"))
    check = UpdateCheck(current="3.17.0", directory=str(tmp_path))
    assert check.can_install() is False
    with pytest.raises(UpdateError, match="SSH"):
        check.install(user="pi")


# -- the web page and the API ---------------------------------------------------------

class _Frame:
    def __init__(self, check):
        self.config = Config()
        self.updates = check
        self.saved = 0
        self._state = State(update=check.snapshot(start_check=False))

    def state(self):
        return self._state

    def save_config(self):
        self.saved += 1


def _client(frame):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from picframe3.control.http import HttpServer

    return TestClient(HttpServer(frame, frame.config.http).api,
                      raise_server_exceptions=False)


def test_look_now_and_the_log(tmp_path, monkeypatch):
    monkeypatch.setattr(updates, "state_dir", lambda: str(tmp_path))
    (tmp_path / updates.LOG_FILE).write_text("\x1b[1mpicframe3 updater\x1b[0m\nok\n")
    check = UpdateCheck(current="3.17.0", fetch=lambda: "3.18.0", directory=str(tmp_path))
    client = _client(_Frame(check))

    reply = client.post("/api/update/check")
    assert reply.status_code == 200
    assert reply.json()["available"] is True and reply.json()["latest"] == "3.18.0"

    log = client.get("/api/update/log").json()["log"]
    assert log == "picframe3 updater\nok", "terminal colours are taken out"


def test_the_button_reports_why_it_could_not_start(tmp_path, monkeypatch):
    check = UpdateCheck(current="3.17.0", directory=str(tmp_path))

    def refuse(user=None):
        raise UpdateError("an update is already running")

    monkeypatch.setattr(check, "install", refuse)
    reply = _client(_Frame(check)).post("/api/update/install")
    assert reply.status_code == 503
    assert "already running" in reply.json()["detail"]


def test_unsaved_settings_are_saved_before_the_update_restarts_the_frame(tmp_path,
                                                                         monkeypatch):
    check = UpdateCheck(current="3.17.0", directory=str(tmp_path))
    started = []
    monkeypatch.setattr(check, "install", lambda user=None: started.append(1))
    frame = _Frame(check)
    frame._state.unsaved_changes = True
    reply = _client(frame).post("/api/update/install")
    assert reply.status_code == 200 and reply.json()["saved"] is True
    assert frame.saved == 1 and started == [1]


def test_the_note_lives_beside_the_version_on_the_settings_page():
    html = (ROOT / "src/picframe3/web/index.html").read_text()
    js = (ROOT / "src/picframe3/web/app.js").read_text()
    assert html.index('id="frame-version"') < html.index('id="update-note"')
    for needle in ('"/api/update/check"', '"/api/update/install?save=true"',
                   '"/api/update/log"', "function renderUpdate()"):
        assert needle in js
    # A quiet note: no browser notification, no alert box of its own.
    assert "Notification" not in js


def test_mqtt_never_hears_about_updates():
    """The owner asked for a note on the settings page and nothing else."""
    pytest.importorskip("aiomqtt")
    from picframe3.control.mqtt import MqttBridge

    class App:
        def __init__(self):
            self.config = Config()
            self.started = 0.0

        def state(self):
            return State(update={"available": True, "latest": "9.9.9"})

    class Client:
        def __init__(self):
            self.payloads = []

        async def publish(self, topic, payload, **kwargs):
            self.payloads.append(payload)

    app = App()
    bridge = MqttBridge(app, app.config.mqtt)
    client = Client()
    asyncio.run(bridge._publish_state(client, force=True))
    state = json.loads(client.payloads[0])
    assert "update" not in state
    assert "9.9.9" not in client.payloads[0]


# -- what setup installs ---------------------------------------------------------------

def test_setup_installs_the_helper_unit_and_one_narrow_rule(monkeypatch):
    from picframe3 import wizard

    written = {}
    monkeypatch.setattr(wizard, "write_as_root",
                        lambda text, dest, mode="0644": written.setdefault(dest, (text, mode)) or True)
    monkeypatch.setattr(wizard, "run_root", lambda cmd: subprocess.CompletedProcess(cmd, 0))
    monkeypatch.setattr(wizard.os.path, "isdir", lambda p: p == "/etc/polkit-1")
    assert wizard.install_update_support("frame") is True

    helper, mode = written[wizard.UPDATE_HELPER]
    assert mode == "0755" and helper.startswith("#!/usr/bin/env bash")
    unit, _ = written[wizard.UPDATE_UNIT]
    assert "User=" not in unit, "runs as root, so it needs no password"
    assert "ExecStart=/usr/local/lib/picframe3/update-helper %i" in unit
    rule, _ = written[wizard.UPDATE_POLKIT_RULE]
    assert '"picframe3-update@frame.service"' in rule
    assert 'action.lookup("verb") === "start"' in rule
    assert "@USER@" not in rule.split("polkit.addRule", 1)[1]


def test_the_three_files_ship_inside_the_wheel():
    pyproject = (ROOT / "pyproject.toml").read_text()
    for name in ("update-helper.sh", "picframe3-update@.service",
                 "65-picframe3-update.rules"):
        assert f'"packaging/{name}" = "picframe3/data/{name}"' in pyproject


def test_uninstall_takes_them_away_again():
    cli = (ROOT / "src/picframe3/cli.py").read_text()
    assert "UPDATE_POLKIT_RULE, UPDATE_UNIT, UPDATE_HELPER" in cli


# -- the system files, in one list for setup and the helper -------------------------

def test_the_helper_and_setup_fill_the_files_in_the_same_way(tmp_path):
    from picframe3 import system_files, wizard

    # A venv that exists, for the same reason as in the test of the recovery
    # step below: otherwise setup falls back to a picframe3 on the PATH.
    venv_bin = tmp_path / "venv" / "bin"
    venv_bin.mkdir(parents=True)
    (venv_bin / "picframe3").write_text("#!/bin/sh\n")

    for name in ("50-picframe3-network.rules", "55-picframe3-power.rules",
                 "60-picframe3-syncthing.rules", "65-picframe3-update.rules"):
        text = (PACKAGING / name).read_text()
        assert system_files.render(name, text, "frame", "/x") == wizard._rule_for("frame", name)
    unit = system_files.render("picframe3.service", (PACKAGING / "picframe3.service").read_text(),
                               "frame", str(venv_bin / "picframe3"))
    assert unit == wizard._service_unit("frame", venv_bin)


def test_every_file_setup_writes_is_in_the_list():
    from picframe3 import system_files, wizard

    listed = {dest for _n, dest, *_ in system_files.FILES}
    for path in (wizard.SERVICE_UNIT, wizard.UDEV_RULE, wizard.POLKIT_RULE,
                 wizard.POWER_POLKIT_RULE, wizard.SYNC_POLKIT_RULE, wizard.SYNC_HELPER,
                 wizard.SYNC_ON_UNIT, wizard.SYNC_OFF_UNIT, wizard.UPDATE_POLKIT_RULE,
                 wizard.UPDATE_HELPER, wizard.UPDATE_UNIT, wizard.WIFI_POWERSAVE_CONF,
                 wizard.JOURNAL_CONF):
        assert path in listed, path
    for name, *_ in system_files.FILES:
        assert (PACKAGING / name).is_file(), name


def test_it_runs_with_nothing_but_the_standard_library(tmp_path):
    """The helper runs it as root with `python3 -I`, straight out of the
    download, so that root never imports anything from the frame's venv."""
    source = (ROOT / "src/picframe3/system_files.py").read_text()
    assert "from ." not in source and "import picframe3" not in source
    result = subprocess.run([sys.executable, "-I", str(ROOT / "src/picframe3/system_files.py"),
                             "--help"], capture_output=True, text=True)
    assert result.returncode == 0


def test_installing_keeps_a_copy_and_restoring_puts_it_back(tmp_path):
    from picframe3 import system_files

    root = tmp_path / "sys"
    (root / "etc/polkit-1/rules.d").mkdir(parents=True)
    unit = root / "etc/systemd/system/picframe3@.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("OLD UNIT\n")
    (root / "usr/local/bin").mkdir(parents=True)
    os.symlink("/old/venv/bin/picframe3", root / "usr/local/bin/picframe3")

    written = system_files.install(str(PACKAGING), "frame", "/new/venv/bin",
                                   root=str(root), backup=str(tmp_path / "backup"))
    assert "/etc/polkit-1/rules.d/65-picframe3-update.rules" in written
    assert "/etc/udev/rules.d/99-picframe3.rules" not in written, "no udev, no udev rule"
    assert "ExecStart=/new/venv/bin/picframe3 run" in unit.read_text()
    rule = (root / "etc/polkit-1/rules.d/65-picframe3-update.rules").read_text()
    assert '"picframe3-update@frame.service"' in rule
    helper = root / "usr/local/lib/picframe3/update-helper"
    assert helper.stat().st_mode & 0o777 == 0o755
    assert os.readlink(root / "usr/local/bin/picframe3") == "/new/venv/bin/picframe3"

    system_files.restore(str(tmp_path / "backup"), root=str(root))
    assert unit.read_text() == "OLD UNIT\n"
    assert not helper.exists(), "a file that was not there before goes again"
    assert not (root / "etc/polkit-1/rules.d/65-picframe3-update.rules").exists()
    assert os.readlink(root / "usr/local/bin/picframe3") == "/old/venv/bin/picframe3"

    # And with no link there before, there is none after.
    os.unlink(root / "usr/local/bin/picframe3")
    shutil.rmtree(tmp_path / "backup")
    system_files.install(str(PACKAGING), "frame", "/new/venv/bin",
                         root=str(root), backup=str(tmp_path / "backup"))
    system_files.restore(str(tmp_path / "backup"), root=str(root))
    assert not os.path.lexists(root / "usr/local/bin/picframe3")


def test_root_never_runs_the_users_code_or_writes_into_the_home_directory():
    """The safety rule of the whole design, checked line by line: anything
    from the venv is run through as_user, and the system files are installed
    from the download by its own system_files.py with the system's Python."""
    helper = (PACKAGING / "update-helper.sh").read_text()
    for line in helper.splitlines():
        code = line.split("#", 1)[0]
        if '"$VENV/bin/' in code and "--venv-bin" not in code:
            assert "as_user" in code, line
    assert 'python3 -I "$SRC/src/picframe3/system_files.py" install' in helper
    assert "exec > >(as_user" in helper, "the log is written by the user"
    assert "| as_user sh -c 'cat > \"$1.tmp\"" in helper, "and so is the status"


# -- the helper itself, run against a fake frame ----------------------------------------

FAKE_PICFRAME = """#!/usr/bin/env bash
echo "picframe3 {version}"
"""

#: The venv's pip. What the "new version" does is decided by the test.
FAKE_PIP = """#!/usr/bin/env bash
case "$*" in *"pip wheel"*) exit 0 ;; esac
case "$(cat "$FAKE/pip" 2>/dev/null)" in
  broken)
    printf '#!/usr/bin/env bash\\necho "picframe3 3.18.0-half"\\n' > "$(dirname "$0")/picframe3"
    echo "error: no space left on device"; exit 1 ;;
  slow)
    printf '#!/usr/bin/env bash\\necho "picframe3 3.18.0-half"\\n' > "$(dirname "$0")/picframe3"
    touch "$FAKE/pip-started"; sleep 30 ;;
  *)
    echo "installing from $*"
    printf '#!/usr/bin/env bash\\necho "picframe3 3.18.0"\\n' > "$(dirname "$0")/picframe3"
    echo "updates: {check: true}" >> "$HOME/.config/picframe3/config.yaml" ;;
esac
"""

FAKE_TOOLS = {
    "curl": """#!/usr/bin/env bash
while [ $# -gt 0 ]; do
  if [ "$1" = "-o" ]; then cp "$FAKE/source.tar.gz" "$2"; exit 0; fi
  shift
done
exit 1
""",
    "udevadm": "#!/usr/bin/env bash\nexit 0\n",
    # systemd, as far as the helper asks it anything. Starting the frame
    # brings up whatever version is installed -- or not, if the test says the
    # new one crashes.
    "systemctl": """#!/usr/bin/env bash
echo "$*" >> "$FAKE/systemctl.log"
case "$1" in
  show)
    case "$3" in
      MainPID) cat "$FAKE/mainpid" 2>/dev/null || echo 0 ;;
      ActiveState)
        if [ "$5" = "picframe3-update@$FAKE_USER.service" ]; then
          cat "$FAKE/update-unit" 2>/dev/null || echo inactive
        else
          cat "$FAKE/activestate" 2>/dev/null || echo active
        fi ;;
      NRestarts) cat "$FAKE/nrestarts" 2>/dev/null || echo 0 ;;
    esac ;;
  start|restart)
    v="$("$FAKE_HOME/.local/share/picframe3/venv/bin/picframe3" --version | awk '{print $NF}')"
    if [ "$v" = "3.18.0" ] && [ -f "$FAKE/crash" ]; then
      echo 0 > "$FAKE/mainpid"; echo failed > "$FAKE/activestate"
    elif [ "$v" = "3.18.0" ] && [ -f "$FAKE/loop" ]; then
      echo 0 > "$FAKE/mainpid"; echo activating > "$FAKE/activestate"
      echo 5 > "$FAKE/nrestarts"
    else
      pid=$(( $(cat "$FAKE/mainpid" 2>/dev/null || echo 500) + 1 ))
      echo "$pid" > "$FAKE/mainpid"; echo active > "$FAKE/activestate"
      echo "$v $pid" > "$FAKE_HOME/.local/share/picframe3/update/running"
    fi ;;
esac
exit 0
""",
}

#: The installer inside the fake download, as the helper calls it: system
#: packages only.
FAKE_INSTALLER = """#!/usr/bin/env bash
[ "$PICFRAME_ONLY" = "packages" ] || { echo "called without PICFRAME_ONLY"; exit 9; }
[ -f "$FAKE/apt-fails" ] && { echo "E: Unable to locate package"; exit 100; }
echo "   ✓ installing 18 system packages (0:03)"
"""


@pytest.fixture
def fake_frame(tmp_path):
    if shutil.which("bash") is None or sys.platform == "win32":
        pytest.skip("needs bash")
    import getpass
    import tarfile

    user = getpass.getuser()
    home = tmp_path / "home"
    share = home / ".local/share/picframe3"
    venv_bin = share / "venv/bin"
    venv_bin.mkdir(parents=True)
    (venv_bin / "picframe3").write_text(FAKE_PICFRAME.format(version="3.17.0"))
    (venv_bin / "pip").write_text(FAKE_PIP)
    for tool in ("picframe3", "pip"):
        (venv_bin / tool).chmod(0o755)
    (venv_bin / "some-library.py").write_text("old library\n")
    config = home / ".config/picframe3/config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("slideshow: {interval: 200}\n")
    state = share / "update"
    state.mkdir(parents=True)

    fake = tmp_path / "fake"
    tools = fake / "bin"
    tools.mkdir(parents=True)
    for name, text in FAKE_TOOLS.items():
        (tools / name).write_text(text)
        (tools / name).chmod(0o755)
    (fake / "mainpid").write_text("555\n")
    (state / "running").write_text("3.17.0 555\n")
    drm = fake / "drm/card1-HDMI-A-1"
    drm.mkdir(parents=True)
    (drm / "status").write_text("connected\n")

    # What GitHub would hand over: the real packaging and system_files.py,
    # and an installer that only pretends to install packages.
    tree = fake / "src/Digital-Picture-Frame-Pi-2026-main"
    shutil.copytree(PACKAGING, tree / "packaging")
    (tree / "packaging/install.sh").write_text(FAKE_INSTALLER)
    (tree / "src/picframe3").mkdir(parents=True)
    shutil.copy(ROOT / "src/picframe3/system_files.py", tree / "src/picframe3/system_files.py")
    (tree / "pyproject.toml").write_text('[project]\nname = "picframe3"\nversion = "3.18.0"\n')
    with tarfile.open(fake / "source.tar.gz", "w:gz") as tar:
        tar.add(tree, arcname=tree.name)

    sysroot = tmp_path / "sys"
    (sysroot / "etc/polkit-1/rules.d").mkdir(parents=True)
    old_unit = sysroot / "etc/systemd/system/picframe3@.service"
    old_unit.parent.mkdir(parents=True)
    old_unit.write_text("OLD UNIT\n")
    scratch = tmp_path / "var-tmp"
    scratch.mkdir()

    def environ(**env):
        return {
            **os.environ, "FAKE": str(fake), "FAKE_USER": user, "FAKE_HOME": str(home),
            "PATH": f"{tools}:{os.environ['PATH']}",
            "PICFRAME_UPDATE_HOME": str(home), "PICFRAME_UPDATE_SYSROOT": str(sysroot),
            "PICFRAME_UPDATE_TMP": str(scratch),
            "PICFRAME_UPDATE_WAIT": "5", "PICFRAME_UPDATE_SETTLE": "0",
            "PICFRAME_UPDATE_POLL": "0.1", "PICFRAME_UPDATE_DRM": str(fake / "drm"),
            **env,
        }

    def outcome(code):
        status = json.loads((state / "status.json").read_text())
        log = (state / "update.log").read_text() if (state / "update.log").exists() else ""
        version = subprocess.run([str(venv_bin / "picframe3"), "--version"],
                                 capture_output=True, text=True).stdout.strip()
        calls = (fake / "systemctl.log").read_text() if (fake / "systemctl.log").exists() else ""
        return code, status, log, version, config.read_text(), calls

    def run(pip="good", *args, **env):
        (fake / "pip").write_text(pip)
        result = subprocess.run(["bash", str(PACKAGING / "update-helper.sh"), *(args or (user,))],
                                env=environ(**env), capture_output=True, text=True, timeout=60)
        return outcome(result.returncode)

    def start(pip, **env):
        (fake / "pip").write_text(pip)
        return subprocess.Popen(["bash", str(PACKAGING / "update-helper.sh"), user],
                                env=environ(**env), start_new_session=True)

    run.start, run.outcome, run.user = start, outcome, user
    run.home, run.share, run.fake, run.state = home, share, fake, state
    run.sysroot, run.old_unit, run.scratch = sysroot, old_unit, scratch
    return run


def test_a_good_update_ends_on_the_new_version(fake_frame):
    code, status, log, version, config, calls = fake_frame("good")
    assert code == 0, log
    assert version == "picframe3 3.18.0"
    assert status["state"] == "done"
    assert (status["from"], status["to"]) == ("3.17.0", "3.18.0")
    assert "updates:" in config, "the new version's settings are kept"
    assert "18 system packages" in log, "the system packages step ran"
    assert "Digital-Picture-Frame-Pi-2026-main[all]" in log, "pip got the download"
    unit = fake_frame.old_unit.read_text()
    assert "ExecStart=" in unit and "/venv/bin/picframe3 run" in unit, "new system files"
    assert (fake_frame.sysroot / "etc/polkit-1/rules.d/65-picframe3-update.rules").exists()
    assert f"restart picframe3@{fake_frame.user}.service" in calls
    assert not (fake_frame.share / "venv.previous").exists(), "the copy is removed"
    assert not list(fake_frame.state.glob("work.*")), "and so is the download"
    assert not list(fake_frame.scratch.iterdir())


def test_an_install_that_fails_puts_the_old_version_back(fake_frame):
    code, status, log, version, config, calls = fake_frame("broken")
    assert code != 0
    assert version == "picframe3 3.17.0", "the copy was put back"
    assert config == "slideshow: {interval: 200}\n", "and the config with it"
    assert status["state"] == "failed"
    assert "went back to 3.17.0" in status["message"]
    assert "no space left on device" in log, "the reason is in the log"
    assert f"start picframe3@{fake_frame.user}.service" in calls
    assert fake_frame.old_unit.read_text() == "OLD UNIT\n", "system files untouched"
    assert not (fake_frame.share / "venv.failed").exists()


def test_system_packages_that_fail_change_nothing_that_stays(fake_frame):
    (fake_frame.fake / "apt-fails").touch()
    code, status, log, version, *_ = fake_frame("good")
    assert code != 0
    assert "Unable to locate package" in log
    assert version == "picframe3 3.17.0"
    assert "system packages" in status["message"]


def test_a_new_version_that_does_not_start_is_rolled_back_with_its_system_files(fake_frame):
    (fake_frame.fake / "crash").touch()
    code, status, log, version, _, _ = fake_frame("good")
    assert code != 0, log
    assert version == "picframe3 3.17.0"
    assert status["state"] == "failed"
    assert "did not start properly" in status["message"]
    assert "Nothing of yours was lost" in status["message"], "the old one came back up"
    assert fake_frame.old_unit.read_text() == "OLD UNIT\n", "old system files back"
    assert not (fake_frame.sysroot / "etc/polkit-1/rules.d/65-picframe3-update.rules").exists()


def test_a_new_version_that_keeps_restarting_is_rolled_back_at_once(fake_frame):
    (fake_frame.fake / "loop").touch()
    started = time.monotonic()
    code, status, log, version, _, _ = fake_frame("good", PICFRAME_UPDATE_WAIT="60")
    assert code != 0
    assert "keeps restarting" in log
    assert time.monotonic() - started < 30, "not the whole wait"
    assert version == "picframe3 3.17.0"


def test_a_screen_that_is_switched_off_waits(fake_frame):
    (fake_frame.fake / "drm/card1-HDMI-A-1/status").write_text("disconnected\n")
    code, status, _, version, _, calls = fake_frame("good")
    assert code != 0
    assert version == "picframe3 3.17.0"
    assert "screen" in status["message"] and "Nothing was changed" in status["message"]
    assert "restart" not in calls


def test_the_page_is_told_which_step_is_running(fake_frame):
    import signal

    process = fake_frame.start("slow")
    status_file = fake_frame.state / "status.json"

    def says_step_3():
        try:
            return "Step 3 of 5" in json.loads(status_file.read_text())["message"]
        except (OSError, ValueError, KeyError):
            return False

    assert _wait_for(says_step_3, 20)
    os.killpg(process.pid, signal.SIGTERM)
    process.wait(timeout=30)


def test_an_update_stopped_halfway_goes_back(fake_frame):
    """The unit's timeout or a shutdown stops the helper mid-install."""
    import signal

    process = fake_frame.start("slow")
    assert _wait_for(lambda: (fake_frame.fake / "pip-started").exists(), 20)
    os.killpg(process.pid, signal.SIGTERM)
    code = process.wait(timeout=30)
    code, status, log, version, config, _ = fake_frame.outcome(code)
    assert code != 0
    assert version == "picframe3 3.17.0"
    assert "stopped before it finished" in status["message"]
    assert status["state"] == "failed"


def test_an_update_cut_off_by_a_power_cut_is_undone_before_the_next_start(fake_frame):
    share, state = fake_frame.share, fake_frame.state
    shutil.copytree(share / "venv", share / "venv.previous", symlinks=True)
    (share / "venv/bin/picframe3").write_text(FAKE_PICFRAME.format(version="3.18.0-half"))
    (state / "status.json").write_text(json.dumps(
        {"state": "running", "from": "3.17.0", "to": "", "started": 100,
         "updated": 100, "message": "Step 3 of 5"}))
    code, status, _, version, _, calls = fake_frame("good", "--recover", fake_frame.user)
    assert code == 0
    assert version == "picframe3 3.17.0"
    assert status["state"] == "failed" and "cut off" in status["message"]
    assert "start" not in calls, "the frame's own unit is starting; nothing else to do"


def test_recovery_leaves_an_update_that_is_still_working_alone(fake_frame):
    share, state = fake_frame.share, fake_frame.state
    shutil.copytree(share / "venv", share / "venv.previous", symlinks=True)
    (share / "venv/bin/picframe3").write_text(FAKE_PICFRAME.format(version="3.18.0"))
    running = {"state": "running", "from": "3.17.0", "to": "", "started": 100,
               "updated": 100, "message": "Step 5 of 5: restarting the frame"}
    (state / "status.json").write_text(json.dumps(running))
    (fake_frame.fake / "update-unit").write_text("activating\n")
    fake_frame("good", "--recover", fake_frame.user)
    assert json.loads((state / "status.json").read_text()) == running
    assert (share / "venv.previous").exists()


def test_recovery_does_nothing_on_an_ordinary_start(fake_frame):
    code = subprocess.run(
        ["bash", str(PACKAGING / "update-helper.sh"), "--recover", fake_frame.user],
        env={**os.environ, "PICFRAME_UPDATE_HOME": str(fake_frame.home)}).returncode
    assert code == 0
    assert not (fake_frame.state / "status.json").exists()


def test_a_unit_name_that_is_not_a_user_name_is_refused(fake_frame):
    result = subprocess.run(["bash", str(PACKAGING / "update-helper.sh"), "../../etc"],
                            capture_output=True, text=True)
    assert result.returncode != 0 and "not a user name" in result.stderr


def test_the_frames_unit_runs_the_recovery_before_every_start(tmp_path):
    unit = (PACKAGING / "picframe3.service").read_text()
    assert ("ExecStartPre=-/usr/local/lib/picframe3/update-helper --recover %i"
            in unit)
    from picframe3 import wizard

    # A venv that exists: for a path that does not, _service_unit falls back to
    # whatever picframe3 is on the PATH, and on CI there is one.
    venv_bin = tmp_path / "venv" / "bin"
    venv_bin.mkdir(parents=True)
    (venv_bin / "picframe3").write_text("#!/bin/sh\n")
    written = wizard._service_unit("pi", venv_bin)
    assert f"ExecStart={venv_bin}/picframe3 run" in written
    assert "ExecStartPre=-/usr/local/lib/picframe3/update-helper --recover %i" in written


def test_the_status_file_is_always_valid_json_for_the_page(fake_frame):
    _, status, *_ = fake_frame("broken")
    assert set(status) == {"state", "from", "to", "started", "updated", "message"}
    assert isinstance(status["started"], int) and isinstance(status["updated"], int)


def test_no_polkit_rule_is_ever_written_before_the_files_it_names():
    """A rule naming a unit with no file of its own lets the frame's user
    create a transient unit of that name, as root, with its own command."""
    from picframe3 import system_files

    kinds = [dest.startswith("/etc/polkit-1/") for _n, dest, *_ in system_files.FILES]
    first_rule = kinds.index(True)
    assert all(kinds[first_rule:]), "every rule comes after every unit and helper"


def test_setup_writes_no_update_rule_when_the_unit_could_not_be_written(monkeypatch):
    from picframe3 import wizard

    written = []

    def write(text, dest, mode="0644"):
        written.append(dest)
        return dest != wizard.UPDATE_UNIT          # the unit fails

    monkeypatch.setattr(wizard, "write_as_root", write)
    monkeypatch.setattr(wizard, "run_root", lambda cmd: subprocess.CompletedProcess(cmd, 0))
    monkeypatch.setattr(wizard.os.path, "isdir", lambda p: True)
    assert wizard.install_update_support("frame") is False
    assert wizard.UPDATE_POLKIT_RULE not in written


def test_a_tampered_backup_list_cannot_point_restore_anywhere_else(tmp_path):
    from picframe3 import system_files

    root = tmp_path / "sys"
    victim = root / "etc/shadow"
    victim.parent.mkdir(parents=True)
    victim.write_text("secret\n")
    outside = tmp_path / "elsewhere"
    outside.write_text("planted\n")
    backup = tmp_path / "backup"
    backup.mkdir()
    (backup / "manifest.json").write_text(json.dumps([
        {"dest": "/etc/shadow", "absent": True},
        {"dest": "/etc/systemd/system/picframe3@.service", "saved": str(outside), "mode": 420},
    ]))
    system_files.restore(str(backup), root=str(root))
    assert victim.read_text() == "secret\n"
    assert not (root / "etc/systemd/system/picframe3@.service").exists()


def test_install_sh_in_packages_mode_never_runs_the_venv():
    text = (PACKAGING / "install.sh").read_text()
    probe = text.index('[ -x "$VENV/bin/picframe3" ]')
    assert '[ -z "$ONLY_PACKAGES" ] && [ -x "$VENV/bin/picframe3" ]' in text[probe - 60:probe + 40]
    assert "dpkg --configure -a" in text


@pytest.mark.skipif(not (hasattr(os, "geteuid") and os.geteuid() == 0
                         and os.environ.get("PICFRAME_TEST_AS_ROOT") == "1"),
                    reason="creates a user account; set PICFRAME_TEST_AS_ROOT=1 as root")
def test_as_root_everything_in_the_home_directory_belongs_to_the_user(tmp_path):
    """The real arrangement: the helper as root, the frame as another user,
    and nothing in that user's home ends up root's."""
    import pwd
    import tarfile

    user = "pf3update"
    subprocess.run(["useradd", "-m", user], check=False, capture_output=True)
    try:
        info = pwd.getpwnam(user)
        home = Path(info.pw_dir)
        share = home / ".local/share/picframe3"
        venv_bin = share / "venv/bin"
        venv_bin.mkdir(parents=True)
        (venv_bin / "picframe3").write_text(FAKE_PICFRAME.format(version="3.17.0"))
        (venv_bin / "pip").write_text(FAKE_PIP)
        for tool in ("picframe3", "pip"):
            (venv_bin / tool).chmod(0o755)
        (home / ".config/picframe3").mkdir(parents=True)
        (home / ".config/picframe3/config.yaml").write_text("x: 1\n")
        (share / "update").mkdir()
        subprocess.run(["chown", "-R", f"{user}:{user}", str(home)], check=True)

        base = Path(tempfile.mkdtemp(prefix="pf3-root-", dir="/var/tmp"))
        os.chmod(base, 0o755)
        fake, sysroot, scratch = base / "fake", base / "sys", base / "scratch"
        tools = fake / "bin"
        tools.mkdir(parents=True)
        for name, text in FAKE_TOOLS.items():
            (tools / name).write_text(text)
            (tools / name).chmod(0o755)
        (fake / "mainpid").write_text("555\n")
        (fake / "pip").write_text("good")
        drm = fake / "drm/card1-HDMI-A-1"
        drm.mkdir(parents=True)
        (drm / "status").write_text("connected\n")
        tree = fake / "src/Digital-Picture-Frame-Pi-2026-main"
        shutil.copytree(PACKAGING, tree / "packaging")
        (tree / "packaging/install.sh").write_text(FAKE_INSTALLER)
        (tree / "src/picframe3").mkdir(parents=True)
        shutil.copy(ROOT / "src/picframe3/system_files.py", tree / "src/picframe3/system_files.py")
        (tree / "pyproject.toml").write_text('[project]\nversion = "3.18.0"\n')
        with tarfile.open(fake / "source.tar.gz", "w:gz") as tar:
            tar.add(tree, arcname=tree.name)
        for path in [fake, *fake.rglob("*")]:
            os.chmod(path, 0o755 if path.is_dir() or path.parent == tools else 0o644)
        (sysroot / "etc/polkit-1/rules.d").mkdir(parents=True)
        scratch.mkdir()
        env = {**os.environ, "FAKE": str(fake), "FAKE_USER": user, "FAKE_HOME": str(home),
               "PATH": f"{tools}:{os.environ['PATH']}",
               "PICFRAME_UPDATE_SYSROOT": str(sysroot), "PICFRAME_UPDATE_TMP": str(scratch),
               "PICFRAME_UPDATE_WAIT": "5", "PICFRAME_UPDATE_SETTLE": "0",
               "PICFRAME_UPDATE_POLL": "0.1", "PICFRAME_UPDATE_DRM": str(fake / "drm")}
        env.pop("PICFRAME_UPDATE_HOME", None)
        # The marker the frame would write as itself.
        marker = share / "update/running"
        result = subprocess.run(["bash", str(PACKAGING / "update-helper.sh"), user],
                                env=env, capture_output=True, text=True, timeout=60)
        status = json.loads((share / "update/status.json").read_text())
        assert result.returncode == 0, (share / "update/update.log").read_text()
        assert status["state"] == "done"
        roots = [str(p) for p in home.rglob("*")
                 if p.lstat().st_uid != info.pw_uid and p != marker]
        assert roots == [], "root left files in the user's home"
        assert all(p.lstat().st_uid == 0 for p in sysroot.rglob("*"))
    finally:
        subprocess.run(["userdel", "-r", user], capture_output=True)
        shutil.rmtree(locals().get("base", "/nonexistent"), ignore_errors=True)


def test_every_polkit_rule_names_only_units_picframe3_writes_itself():
    """Syncthing's own syncthing@<user> was in the Syncthing rule: on a frame
    without Syncthing that name has no file, and systemd then lets the frame's
    user create a transient unit of that name, as root."""
    import re

    from picframe3 import system_files

    ours = {Path(dest).name.replace("@.service", "@@USER@.service")
            for _n, dest, *_ in system_files.FILES if dest.endswith(".service")}
    for rule in PACKAGING.glob("*.rules"):
        if not rule.name[:2].isdigit() or rule.name.startswith("99-"):
            continue
        code = "".join(line for line in rule.read_text().splitlines(True)
                       if not line.lstrip().startswith("//"))
        for named in re.findall(r'"([^"]+\\.service)"', code):
            assert named in ours, f"{rule.name} names {named}"
