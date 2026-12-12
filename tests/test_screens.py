"""Two screens on one Pi (issue #20): the supervisor, screen 2's settings,
and the lease that each frame runs on.

The hardware parts -- leasing an HDMI port, starting a frame on it -- come
into the supervisor from outside, so what it decides is tried here with
fakes.  The lease itself was tried on a Pi 5 with two 4K monitors with the
test kit in sapnho/picframe3-dual-screen.
"""

from __future__ import annotations

import ctypes
import logging
import os
import signal

import pytest

from picframe3 import screens
from picframe3.config import Config
from picframe3.gfx import drm


@pytest.fixture(autouse=True)
def _ordinary_frame(monkeypatch):
    for name in (screens.SCREEN_ENV, screens.MAIN_CONFIG_ENV, drm.LEASE_FD_ENV):
        monkeypatch.delenv(name, raising=False)
    screens._port_cache.clear()


@pytest.fixture
def main(tmp_path):
    cfg = Config()
    cfg.library.picture_folders = [str(tmp_path / "Pictures")]
    cfg.display.second_screen = True
    cfg.display.connector = "HDMI-A-1"
    cfg.http.port = 9000
    cfg.mqtt.enabled = True
    cfg.mqtt.device_id = "frame"
    cfg.mqtt.topic_prefix = "frame"
    cfg.sync.enabled = True
    cfg.mail.enabled = True
    cfg.input.gpio_buttons = {"next": 17}
    cfg.motion.enabled = True
    cfg.logging.file = str(tmp_path / "logs" / "picframe3.log")
    cfg.mail.host, cfg.mail.username, cfg.mail.password = "imap.x", "me", "secret"
    cfg.save(str(tmp_path / "config.yaml"))
    return cfg


# --------------------------------------------------------------------------
# Screen 2's settings
# --------------------------------------------------------------------------

def test_screen_two_starts_from_screen_ones_settings_with_its_own_places(main, tmp_path):
    two = screens.make_second_config(main)
    assert two.library.picture_folders == main.library.picture_folders
    assert two.slideshow.interval == main.slideshow.interval
    assert two.http.port == 9001
    assert two.library.database == "~/.local/share/picframe3/screen2/library.db3"
    assert two.library.deleted_folder == "~/.local/share/picframe3/screen2/deleted"
    assert two.geo.cache == "~/.local/share/picframe3/screen2/geocache.db3"
    assert two.display.second_screen is False
    assert two.display.connector is None
    # Ready to be a Home Assistant device of its own, but not switched on.
    assert two.mqtt.enabled is False
    assert (two.mqtt.device_id, two.mqtt.topic_prefix) == ("frame_2", "frame_2")
    assert two.mqtt.device_name.endswith(" 2")
    assert two.mcp.enabled is False
    assert two.logging.file.endswith("picframe3-2.log")
    # The mailbox is screen 1's, password and all; and one sound output.
    assert (two.mail.host, two.mail.username, two.mail.password) == ("", "", "")
    assert two.slideshow.video_mute is True
    # What only one frame on the Pi may do stays with screen 1.
    assert not (two.sync.enabled or two.mail.enabled or two.network.enabled
                or two.motion.enabled or two.updates.check)
    assert not (two.input.keyboard or two.input.touch or two.input.mouse)
    assert two.input.gpio_buttons == {}


def test_screen_two_lives_beside_screen_one_and_is_written_once(main, tmp_path):
    path = screens.second_config_path(main)
    assert path == str(tmp_path / "screen2.yaml")
    assert screens.load_second_config(main) == path
    edited = Config.from_file(path)
    edited.library.picture_folders = ["/media/other"]
    edited.save(path)
    screens.load_second_config(main)
    assert Config.from_file(path).library.picture_folders == ["/media/other"]


def test_screen_two_goes_home_when_screen_ones_folder_is_not_writable(main, monkeypatch):
    main.source_path = "/etc/picframe3/config.yaml"
    monkeypatch.setattr(os, "access", lambda *a, **k: False)
    assert screens.second_config_path(main) == os.path.expanduser(
        "~/.config/picframe3/screen2.yaml")


def test_a_hand_edited_screen_two_cannot_fight_screen_one(main):
    two = Config.from_dict(main.as_dict())       # a copy, as if edited by hand
    changed = screens.enforce(two, main)
    assert two.http.port == 9001
    assert two.library.database.startswith("~/.local/share/picframe3/screen2/")
    assert two.mqtt.device_id == "frame_2" and two.mqtt.topic_prefix == "frame_2"
    assert two.logging.file.endswith("picframe3-2.log")
    assert not two.sync.enabled and not two.display.second_screen
    assert two.input.gpio_buttons == {}
    assert {"sync.enabled", "http.port", "library.database", "mqtt.device_id",
            "input.gpio_buttons", "display.second_screen"} <= set(changed)
    assert screens.enforce(two, main) == []        # and nothing twice


def test_screen_two_refuses_what_screen_one_does(monkeypatch):
    for key in ("mail.host", "sync.folder_path", "input.keyboard", "motion.enabled",
                "network.enabled", "updates.check", "display.second_screen"):
        assert screens.refusal(key) is None        # an ordinary frame takes them
    monkeypatch.setenv(screens.SCREEN_ENV, "1")
    assert screens.refusal("mail.host") is None
    monkeypatch.setenv(screens.SCREEN_ENV, "2")
    for key in ("mail.host", "sync.folder_path", "input.keyboard", "motion.enabled",
                "network.enabled", "updates.check", "display.second_screen"):
        assert "screen 1" in screens.refusal(key)
    for key in ("slideshow.interval", "library.picture_folders", "power.schedule",
                "display.rotate", "mqtt.enabled", "http.port"):
        assert screens.refusal(key) is None


def test_the_frame_itself_refuses_them_on_screen_two(main, monkeypatch, caplog):
    from picframe3.app import PicFrame

    monkeypatch.setenv(screens.SCREEN_ENV, "2")
    frame = PicFrame(Config.from_dict(main.as_dict()))
    frame._apply_setting("mail.host", "imap.example.com")
    frame._apply_setting("display.rotate", 90)
    assert frame.config.mail.host == main.mail.host      # unchanged
    assert frame.config.display.rotate == 90
    assert "screen 1" in caplog.text


def test_each_page_links_to_the_other(main, tmp_path, monkeypatch):
    assert screens.other_port(main) is None
    two_path = screens.load_second_config(main)
    two = Config.from_file(two_path)
    two.http.port = 9100
    two.save(two_path)
    monkeypatch.setenv(screens.SCREEN_ENV, "1")
    assert screens.other_port(main) == 9100
    monkeypatch.setenv(screens.SCREEN_ENV, "2")
    monkeypatch.setenv(screens.MAIN_CONFIG_ENV, main.source_path)
    assert screens.other_port(two) == 9000


def test_screen_ones_link_follows_what_enforce_makes_of_screen_twos_port(main):
    path = screens.load_second_config(main)
    two = Config.from_file(path)
    two.http.port = main.http.port            # a hand edit enforce corrects
    two.save(path)
    assert screens.second_port(main) == main.http.port + 1


# --------------------------------------------------------------------------
# The settings page
# --------------------------------------------------------------------------

def test_screen_ones_page_offers_the_switch_and_says_where_screen_two_is(main):
    from picframe3 import uischema

    cards = {j["name"]: j for j in uischema.jobs(main)}
    assert "display.second_screen" in cards["screen"]["fields"]
    assert "second screen on, its page on port 9001" in cards["screen"]["state"]
    assert uischema.needs_restart("display.second_screen")


def test_screen_twos_page_leaves_out_what_screen_one_does(main, monkeypatch):
    from picframe3 import uischema

    monkeypatch.setenv(screens.SCREEN_ENV, "2")
    two = screens.make_second_config(main)
    cards = {j["name"]: j for j in uischema.jobs(two)}
    assert not {"sync", "mail", "motion", "buttons"} & set(cards)
    assert {"pacing", "framing", "library", "sleep", "screen", "ha"} <= set(cards)
    assert "display.second_screen" not in cards["screen"]["fields"]
    sections = {s["name"]: s for s in uischema.schema(two)["sections"]}
    assert not {"sync", "mail", "network", "motion", "input"} & set(sections)
    keys = {f["key"] for f in sections["display"]["fields"]}
    assert "display.second_screen" not in keys and "display.rotate" in keys
    assert "updates.check" not in {f["key"] for f in sections["updates"]["fields"]}


# --------------------------------------------------------------------------
# The lease, in the frame that is handed one
# --------------------------------------------------------------------------

def test_a_frame_on_a_lease_never_takes_the_card(tmp_path):
    fd = os.open(os.devnull, os.O_RDWR)
    try:
        dev = drm.DrmDevice(lease_fd=fd)
        assert dev.is_lease and dev.fd != fd
        dev.become_master()                 # nothing to take: no error
        dev.drop_master()
        dev.close()
        os.fstat(fd)                        # the lease itself is still open
    finally:
        os.close(fd)


def test_the_lease_comes_from_the_environment(monkeypatch):
    assert drm.lease_fd_from_env() is None
    r, w = os.pipe()
    try:
        monkeypatch.setenv(drm.LEASE_FD_ENV, str(r))
        assert drm.lease_fd_from_env() == r
    finally:
        os.close(r)
        os.close(w)
    monkeypatch.setenv(drm.LEASE_FD_ENV, str(r))       # closed now
    assert drm.lease_fd_from_env() is None
    monkeypatch.setenv(drm.LEASE_FD_ENV, "nonsense")
    assert drm.lease_fd_from_env() is None


# --------------------------------------------------------------------------
# Dealing out the ports
# --------------------------------------------------------------------------

class FakeCard:
    """Just enough libdrm for plan_ports: two HDMI ports, two pipelines."""

    def __init__(self, connected=("HDMI-A-1", "HDMI-A-2"), current=None):
        self.fd = 99
        self.path = "/dev/dri/card1"
        self.crtcs = (ctypes.c_uint32 * 2)(100, 101)
        self.conn_ids = (ctypes.c_uint32 * 2)(10, 11)
        self.mode = (drm.ModeInfo * 1)()
        self.mode[0].hdisplay, self.mode[0].vdisplay = 3840, 2400
        current = current or {}
        self.connectors = {}
        self.encoders = {}
        for i, (cid, name) in enumerate(zip((10, 11), ("HDMI-A-1", "HDMI-A-2"), strict=True)):
            enc = drm.Encoder(encoder_id=20 + i, crtc_id=current.get(name, 0),
                              possible_crtcs=0b11)
            self.encoders[20 + i] = enc
            encs = (ctypes.c_uint32 * 1)(20 + i)
            c = drm.Connector(connector_id=cid, encoder_id=20 + i if name in current else 0,
                              connector_type=11, connector_type_id=i + 1,
                              connection=drm.DRM_MODE_CONNECTED if name in connected
                              else drm.DRM_MODE_DISCONNECTED,
                              count_modes=1, modes=self.mode, count_encoders=1,
                              encoders=encs)
            c._keep = encs
            self.connectors[cid] = c

    def install(self, monkeypatch):
        res = drm.Res(count_crtcs=2, crtcs=self.crtcs, count_connectors=2,
                      connectors=self.conn_ids)
        lib = drm.lib
        monkeypatch.setattr(lib, "drmModeGetResources", lambda fd: ctypes.pointer(res),
                            raising=False)
        monkeypatch.setattr(lib, "drmModeFreeResources", lambda p: None, raising=False)
        monkeypatch.setattr(lib, "drmModeGetConnector",
                            lambda fd, cid: ctypes.pointer(self.connectors[cid]), raising=False)
        monkeypatch.setattr(lib, "drmModeGetConnectorCurrent",
                            lambda fd, cid: ctypes.pointer(self.connectors[cid]), raising=False)
        monkeypatch.setattr(lib, "drmModeFreeConnector", lambda p: None, raising=False)
        monkeypatch.setattr(lib, "drmModeGetEncoder",
                            lambda fd, eid: ctypes.pointer(self.encoders[eid]), raising=False)
        monkeypatch.setattr(lib, "drmModeFreeEncoder", lambda p: None, raising=False)


def test_each_monitor_gets_a_pipeline_of_its_own(monkeypatch):
    card = FakeCard(current={"HDMI-A-1": 100})
    card.install(monkeypatch)
    ports = screens.plan_ports(card)
    assert [(p.name, p.connector_id, p.crtc_id) for p in ports] == [
        ("HDMI-A-1", 10, 100), ("HDMI-A-2", 11, 101)]


def test_a_pipeline_leased_to_a_running_frame_is_left_alone(monkeypatch):
    # Screen 1 runs on HDMI-A-2 with pipeline 100; HDMI-A-1, which comes
    # first, must not be offered that one.
    card = FakeCard(current={"HDMI-A-2": 100})
    card.install(monkeypatch)
    ports = screens.plan_ports(card, busy={100}, leased={"HDMI-A-2"})
    assert [(p.name, p.crtc_id) for p in ports] == [("HDMI-A-1", 101)]


def test_a_port_leased_to_a_running_frame_is_not_offered_again(monkeypatch):
    # The card still lists screen 1's port as connected.  Offering it would
    # hand it the only free pipeline and leave the second monitor with none.
    card = FakeCard(current={"HDMI-A-1": 100})
    card.install(monkeypatch)
    ports = screens.plan_ports(card, busy={100}, leased={"HDMI-A-1"})
    assert [(p.name, p.crtc_id) for p in ports] == [("HDMI-A-2", 101)]


def test_only_connected_monitors_count(monkeypatch):
    card = FakeCard(connected=("HDMI-A-2",))
    card.install(monkeypatch)
    assert [p.name for p in screens.plan_ports(card)] == ["HDMI-A-2"]


# --------------------------------------------------------------------------
# The supervisor
# --------------------------------------------------------------------------

class FakeProcess:
    _next_pid = 1000

    def __init__(self):
        FakeProcess._next_pid += 1
        self.pid = FakeProcess._next_pid
        self.code = None
        self.signals = []

    def poll(self):
        return self.code

    def send_signal(self, sig):
        self.signals.append(sig)
        self.code = 0

    def wait(self, timeout=None):
        return self.code

    def kill(self):
        self.code = -9


class Rig:
    """A supervisor on a fake card, with a clock that only moves when told."""

    def __init__(self, tmp_path, monitors=("HDMI-A-1", "HDMI-A-2"), second=True,
                 preferred=None):
        self.monitors = list(monitors)
        self.now = 0.0
        self.leases = []           # (port name, fd)
        self.started = []          # (screen number, port name)
        self.busy_seen = []
        self.up = set()            # screens whose frame has said it is up
        self.announced = 0
        self.probes = 0
        self.main_after_restart = Config()
        self.main_after_restart.display.second_screen = second
        self.sup = screens.Supervisor(
            Config(),
            [screens.Screen(1, str(tmp_path / "config.yaml")),
             screens.Screen(2, str(tmp_path / "screen2.yaml"))],
            ports=self.ports, lease=self.lease, spawn=self.spawn,
            reload_main=lambda: self.main_after_restart,
            ready=lambda screen: screen.number in self.up,
            announce=self._announce,
            clock=lambda: self.now, sleep=lambda s: None, preferred=preferred)

    def _announce(self):
        self.announced += 1

    def ports(self, busy, leased, probe=False):
        self.probes += probe
        self.busy_seen.append((set(busy), set(leased)))
        crtcs = [c for c in (100, 101) if c not in busy]
        return [screens.Port(name, 10 + i, crtcs.pop(0))
                for i, name in enumerate(self.monitors)
                if name not in leased and crtcs]

    def lease(self, port):
        r, w = os.pipe()
        os.close(w)
        self.leases.append((port.name, r))
        return r

    def spawn(self, screen, fd):
        self.started.append((screen.number, screen.port_name))
        return FakeProcess()

    def proc(self, number):
        return self.sup.screens[number - 1].process

    def at(self, seconds):
        self.now = seconds
        return self.sup.step()


def _closed(fd):
    try:
        os.fstat(fd)
    except OSError:
        return True
    return False


def test_both_screens_start_each_on_its_own_port(tmp_path):
    rig = Rig(tmp_path)
    assert rig.at(0) is None
    assert rig.started == [(1, "HDMI-A-1"), (2, "HDMI-A-2")]
    # The supervisor keeps no copy of a lease: when the frame ends, the port
    # goes back by itself.
    assert all(_closed(fd) for _, fd in rig.leases)
    # Screen 2's port was planned around screen 1's running pipeline.
    assert rig.busy_seen[-1] == ({100}, {"HDMI-A-1"})


def test_screen_one_takes_the_port_named_in_the_settings(tmp_path):
    rig = Rig(tmp_path, preferred="hdmi-a-2")
    rig.at(0)
    assert rig.started == [(1, "HDMI-A-2"), (2, "HDMI-A-1")]


def test_a_restart_starts_that_screen_again_on_a_fresh_lease(tmp_path):
    rig = Rig(tmp_path)
    rig.at(0)
    other = rig.proc(2)
    rig.proc(2).code = screens.RESTART
    assert rig.at(0.5) is None
    assert rig.proc(2) is None                      # waits a moment
    rig.at(0.5 + screens.RESTART_DELAY)
    assert rig.started[-1] == (2, "HDMI-A-2")
    assert rig.proc(2) is not other and rig.proc(1).code is None
    assert len(rig.leases) == 3


def test_screen_one_restarting_with_the_second_screen_switched_off_ends_it(tmp_path):
    rig = Rig(tmp_path, second=False)
    rig.at(0)
    rig.proc(1).code = screens.RESTART
    assert rig.at(1) == screens.RESTART             # systemd starts one frame


def test_quit_on_screen_two_stops_that_screen(tmp_path):
    rig = Rig(tmp_path)
    rig.at(0)
    rig.proc(2).code = screens.QUIT
    assert rig.at(1) is None
    rig.at(100)
    assert rig.sup.screens[1].stopped and rig.proc(2) is None
    assert len(rig.started) == 2                    # not started again
    assert rig.proc(1).code is None


def test_quit_on_screen_one_stops_the_frame(tmp_path):
    # Whatever screen 2 is doing: running, waiting for its monitor, or
    # given up on.  Quit and power-off mean the frame.
    rig = Rig(tmp_path, monitors=("HDMI-A-1",))
    rig.at(0)
    rig.proc(1).code = screens.QUIT
    assert rig.at(1) == screens.QUIT


def test_a_screen_that_keeps_crashing_is_given_up_without_the_other(tmp_path, caplog):
    rig = Rig(tmp_path)
    rig.at(0)
    t = 0.0
    for _ in range(screens.CRASH_LIMIT):
        rig.proc(2).code = 1
        t += 1
        rig.at(t)
        t += screens.CRASH_DELAY
        rig.at(t)
    two = rig.sup.screens[1]
    assert two.given_up and rig.proc(2) is None
    assert rig.proc(1).code is None                 # screen 1 never noticed
    assert "stays dark" in caplog.text
    rig.proc(1).code = screens.QUIT
    assert rig.at(t + 1) == screens.QUIT            # quit still means stop


def test_crashes_spread_over_time_are_forgiven(tmp_path):
    rig = Rig(tmp_path)
    rig.at(0)
    t = 0.0
    for _ in range(screens.CRASH_LIMIT * 2):
        rig.proc(2).code = 1
        t += screens.CRASH_WINDOW / 5
        rig.at(t)
        rig.at(t + screens.CRASH_DELAY)
    assert not rig.sup.screens[1].given_up


def test_screen_two_waits_for_its_monitor(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="picframe3.screens")
    rig = Rig(tmp_path, monitors=("HDMI-A-1",))
    rig.at(0)
    assert rig.started == [(1, "HDMI-A-1")]
    assert "waiting for a monitor" in caplog.text
    rig.monitors.append("HDMI-A-2")
    rig.at(1)
    assert len(rig.started) == 1                    # looks again only later
    rig.at(screens.PORT_POLL)
    assert rig.started[-1] == (2, "HDMI-A-2")


def test_with_no_monitor_at_all_it_is_one_ordinary_frame(tmp_path):
    rig = Rig(tmp_path, monitors=())
    with pytest.raises(screens.SingleScreen):
        rig.sup.run()
    assert rig.probes == 1                          # looked at properly, once


def test_each_screen_keeps_its_own_port_when_a_tv_sleeps_at_boot(tmp_path):
    # Screen 1's television is in standby and off the HDMI bus: screen 2
    # starts on its own port, and screen 1 waits for HDMI-A-1 rather than
    # taking the other monitor.
    rig = Rig(tmp_path, monitors=("HDMI-A-2",))
    rig.at(0)
    assert rig.started == [(2, "HDMI-A-2")]
    rig.monitors.insert(0, "HDMI-A-1")
    rig.at(screens.PORT_POLL)
    assert rig.started[-1] == (1, "HDMI-A-1")


def test_the_ports_follow_display_connector():
    assert screens.pinned_ports(None) == ("HDMI-A-1", "HDMI-A-2")
    assert screens.pinned_ports("HDMI-A-2") == ("HDMI-A-2", "HDMI-A-1")
    assert screens.pinned_ports("hdmi-a-2") == ("hdmi-a-2", "HDMI-A-1")


def test_stopping_stops_both_frames(tmp_path):
    rig = Rig(tmp_path)
    procs = []

    def sleep(seconds):
        # The signal handler's part: SIGTERM arrives while the loop waits.
        procs[:] = [rig.proc(1), rig.proc(2)]
        rig.sup.stop_requested = True

    rig.sup._sleep = sleep
    assert rig.sup.run() == 0
    assert len(procs) == 2
    assert all(p.signals == [signal.SIGTERM] for p in procs)


def test_a_refused_lease_counts_as_a_crash(tmp_path):
    rig = Rig(tmp_path)

    def refuse(port):
        raise OSError(16, "busy")

    rig.sup._lease = refuse
    rig.at(0)
    assert rig.started == []
    assert len(rig.sup.screens[0].crashes) == 1


# --------------------------------------------------------------------------
# picframe3 run
# --------------------------------------------------------------------------

def _args(config_path):
    from picframe3.cli import build_parser

    return build_parser().parse_args(["-c", config_path, "run"])


def test_run_hands_over_to_the_supervisor(main, monkeypatch):
    from picframe3 import cli

    seen = []
    monkeypatch.setattr(screens, "supervise",
                        lambda cfg, args: seen.append(cfg.display.second_screen) or 143)
    assert cli.cmd_run(_args(main.source_path)) == 143
    assert seen == [True]


def test_run_falls_back_to_one_screen_when_two_cannot_be_done(main, monkeypatch, capsys):
    from picframe3 import app, cli

    def cannot(cfg, args):
        raise screens.SingleScreen("this Pi cannot share its display card")

    started = []

    class Frame:
        restart_requested = power_off_requested = quit_requested = False

        def __init__(self, cfg):
            started.append(cfg)

        def request_stop(self):
            pass

        async def run(self):
            return 0

        @staticmethod
        def under_systemd():
            return True

    monkeypatch.setattr(screens, "supervise", cannot)
    monkeypatch.setattr(app, "PicFrame", Frame)
    assert cli.cmd_run(_args(main.source_path)) == 0
    assert len(started) == 1
    assert "showing one screen" in capsys.readouterr().err


def test_screen_two_never_supervises_and_keeps_clear(main, monkeypatch, tmp_path):
    from picframe3 import app, cli

    path = screens.load_second_config(main)
    hand = Config.from_file(path)
    hand.sync.enabled = True
    hand.http.port = 9000
    hand.display.second_screen = True
    hand.save(path)
    monkeypatch.setenv(screens.SCREEN_ENV, "2")
    monkeypatch.setenv(screens.MAIN_CONFIG_ENV, main.source_path)
    monkeypatch.setattr(screens, "supervise", lambda *a: pytest.fail("supervised"))
    got = []

    class Frame:
        restart_requested = power_off_requested = quit_requested = False

        def __init__(self, cfg):
            got.append(cfg)

        def request_stop(self):
            pass

        async def run(self):
            return 0

    monkeypatch.setattr(app, "PicFrame", Frame)
    cli.cmd_run(_args(path))
    cfg = got[0]
    assert cfg.http.port == 9001 and not cfg.sync.enabled
    assert not cfg.display.second_screen


def test_a_frame_of_two_leaves_restarting_to_the_supervisor(monkeypatch):
    from picframe3 import cli

    class Frame:
        @staticmethod
        def under_systemd():
            return False

    monkeypatch.setattr(cli.os, "execv", lambda *a: pytest.fail("re-executed"))
    monkeypatch.setenv(screens.SCREEN_ENV, "2")
    assert cli._restart(Frame()) == 0


def test_the_frames_are_started_with_their_own_settings_and_screen(tmp_path):
    args = _args(str(tmp_path / "config.yaml"))
    args.log_level = "DEBUG"
    cmd = screens._frame_command(str(tmp_path / "screen2.yaml"), args)
    assert cmd[1:5] == ["-m", "picframe3", "-c", str(tmp_path / "screen2.yaml")]
    assert cmd[-1] == "run" and "--backend" not in cmd
    assert "-v" in cmd and "DEBUG" in cmd


def test_supervise_hands_each_frame_its_lease_and_its_screen(main, monkeypatch, tmp_path):
    """The real wiring, with a fake card: real processes, real fd passing."""
    import json
    import sys

    report = tmp_path / "report"
    report.mkdir()
    leases = []

    class Card:
        def __init__(self, path=None):
            self.fd, self.path = 7, "/dev/dri/card1"
            self.closed = False

        def become_master(self):
            pass

        def drop_master(self):
            pass

        def close(self):
            self.closed = True

        def create_lease(self, objects):
            r, w = os.pipe()
            os.close(w)
            leases.append((objects, r))
            return r

    monkeypatch.setattr(drm, "DrmDevice", Card)
    monkeypatch.setattr(screens, "plan_ports", lambda dev, busy=(), leased=(), probe=False: [
        p for p in (screens.Port("HDMI-A-1", 10, 100), screens.Port("HDMI-A-2", 11, 101))
        if p.crtc_id not in busy and p.name not in leased])
    # Each "frame" says what it was given, and quits.
    child = (
        "import os, sys, json\n"
        "fd = int(os.environ['PICFRAME3_DRM_LEASE_FD'])\n"
        "os.fstat(fd)\n"
        "n = os.environ['PICFRAME3_SCREEN']\n"
        "json.dump({'config': sys.argv[1], 'main': os.environ['PICFRAME3_MAIN_CONFIG']},\n"
        f"          open(os.path.join({str(report)!r}, n), 'w'))\n"
        "import time\n"
        # Screen 1's quit stops the frame, so it lets screen 2 report first.
        f"while n == '1' and not os.path.exists(os.path.join({str(report)!r}, '2')):\n"
        "    time.sleep(0.01)\n"
        "sys.exit(143)\n"
    )
    monkeypatch.setattr(screens, "_frame_command",
                        lambda path, args: [sys.executable, "-c", child, path])
    real_run = screens.Supervisor.run
    monkeypatch.setattr(screens.Supervisor, "run", lambda self, poll=0.5: real_run(self, 0.01))
    code = screens.supervise(main, _args(main.source_path))
    assert code == screens.QUIT

    one = json.loads((report / "1").read_text())
    two = json.loads((report / "2").read_text())
    assert one["config"] == main.source_path
    assert two["config"] == str(tmp_path / "screen2.yaml")
    assert one["main"] == two["main"] == main.source_path
    # The probe, then one lease per screen, each connector with its own CRTC;
    # none of them still open here.
    assert [objects for objects, _ in leases][-2:] == [[10, 100], [11, 101]]
    assert all(_closed(fd) for _, fd in leases)


def test_the_kms_backend_runs_on_the_lease_it_was_handed(monkeypatch):
    from picframe3.gfx import backend_kms

    opened = {}

    class Stop(Exception):
        pass

    class Device:
        def __init__(self, path=None, *, lease_fd=None):
            opened.update(path=path, lease_fd=lease_fd)
            self.is_lease = lease_fd is not None

        def become_master(self):
            opened["master"] = True

        def find_output(self, connector, mode=""):
            opened["connector"] = connector
            raise Stop

        def drop_master(self):
            pass

        def close(self):
            pass

    r, w = os.pipe()
    try:
        monkeypatch.setattr(drm, "DrmDevice", Device)
        monkeypatch.setenv(drm.LEASE_FD_ENV, str(r))
        with pytest.raises(Stop):
            backend_kms.KmsBackend(device="/dev/dri/card1", connector="HDMI-A-1")
        assert opened["lease_fd"] == r and opened["path"] is None
        # The lease holds one port; a connector from the settings could only
        # make it fail to find that port.
        assert opened["connector"] is None
        monkeypatch.delenv(drm.LEASE_FD_ENV)
        with pytest.raises(Stop):
            backend_kms.KmsBackend(device="/dev/dri/card1", connector="HDMI-A-1")
        assert opened["lease_fd"] is None and opened["connector"] == "HDMI-A-1"
    finally:
        os.close(r)
        os.close(w)


def test_nothing_is_started_again_while_stopping(tmp_path):
    rig = Rig(tmp_path)
    rig.at(0)
    rig.proc(1).code = screens.RESTART
    rig.sup.stop_requested = True
    rig.at(10)
    assert len(rig.started) == 2


def test_screen_twos_web_page_says_no_rather_than_applied(main, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from picframe3.app import PicFrame
    from picframe3.control.http import HttpServer

    monkeypatch.setenv(screens.SCREEN_ENV, "2")
    two = screens.make_second_config(main)
    frame = PicFrame(two)
    sent = []
    frame.bus.submit = lambda command: sent.append(command) or True
    client = TestClient(HttpServer(frame, two.http).api)
    refused = client.patch("/api/config", json={"mail.host": "imap.example.com"})
    assert refused.status_code == 400 and "screen 1" in refused.json()["detail"]
    for path in ("/api/mail/check", "/api/sync/switch", "/api/sync/folder",
                 "/api/sync/device", "/api/sync/device/remove"):
        assert client.post(path, json={}).status_code == 403, path
    assert sent == []
    taken = client.patch("/api/config", json={"slideshow.interval": 30})
    assert taken.status_code == 200 and len(sent) == 1


def test_a_card_that_cannot_be_read_makes_a_screen_wait(tmp_path):
    rig = Rig(tmp_path)
    rig.at(0)
    rig.proc(2).code = screens.RESTART

    def unreadable(busy, leased):
        raise RuntimeError("cannot read the outputs")

    good = rig.sup._ports
    rig.sup._ports = unreadable
    rig.at(5)
    assert rig.at(5 + screens.RESTART_DELAY) is None and rig.proc(2) is None
    assert len(rig.started) == 2
    rig.sup._ports = good
    rig.at(5 + screens.RESTART_DELAY + screens.PORT_POLL)
    assert rig.started[-1] == (2, "HDMI-A-2") and len(rig.started) == 3



# --------------------------------------------------------------------------
# After the review
# --------------------------------------------------------------------------

def test_the_update_button_hears_up_only_when_both_screens_are(tmp_path):
    rig = Rig(tmp_path)
    rig.at(0)
    rig.up.add(1)
    rig.at(1)
    assert rig.announced == 0                       # screen 2 not up yet
    rig.up.add(2)
    rig.at(2)
    rig.at(3)
    assert rig.announced == 1                       # once


def test_a_screen_without_a_monitor_does_not_hold_up_the_update(tmp_path):
    rig = Rig(tmp_path, monitors=("HDMI-A-1",))
    rig.at(0)
    rig.up.add(1)
    rig.at(1)
    assert rig.announced == 1


def test_a_new_version_that_keeps_crashing_one_screen_is_never_called_up(tmp_path):
    rig = Rig(tmp_path)
    rig.at(0)
    rig.up.add(2)
    t = 0.0
    for _ in range(screens.CRASH_LIMIT):
        rig.proc(1).code = 1
        t += 1
        rig.at(t)
        t += screens.CRASH_DELAY
        rig.at(t)
    assert rig.sup.screens[0].given_up
    rig.at(t + 100)
    assert rig.announced == 0                       # so the helper rolls back


def test_the_frames_say_they_are_up_in_files_of_their_own(tmp_path):
    from picframe3 import updates

    updates.mark_running("3.28.0", 111, directory=str(tmp_path),
                         name=screens.ready_name(2))
    assert updates.is_running("3.28.0", 111, directory=str(tmp_path),
                              name=screens.ready_name(2))
    assert not updates.is_running("3.28.0", 112, directory=str(tmp_path),
                                  name=screens.ready_name(2))
    assert not updates.is_running("3.27.0", 111, directory=str(tmp_path),
                                  name=screens.ready_name(2))
    assert not (tmp_path / "running").exists()


def test_the_supervisor_and_the_real_planner_together(tmp_path, monkeypatch):
    card = FakeCard(current={"HDMI-A-1": 100})
    card.install(monkeypatch)
    started = []
    sup = screens.Supervisor(
        Config(), [screens.Screen(1, "a"), screens.Screen(2, "b")],
        ports=lambda busy, leased, probe=False: screens.plan_ports(
            card, busy, leased, probe=probe),
        lease=lambda port: os.open(os.devnull, os.O_RDONLY),
        spawn=lambda screen, fd: started.append(screen.number) or FakeProcess(),
        clock=lambda: 0.0)
    assert sup.any_monitor()
    sup.step()
    assert started == [1, 2]
    assert [s.crtc_id for s in sup.screens] == [100, 101]


def test_looking_for_a_second_monitor_does_not_probe_the_first(monkeypatch):
    card = FakeCard()
    card.install(monkeypatch)
    probed = []
    monkeypatch.setattr(drm.lib, "drmModeGetConnector",
                        lambda fd, cid: probed.append(cid) or ctypes.pointer(card.connectors[cid]),
                        raising=False)
    screens.plan_ports(card)
    assert probed == []
    screens.plan_ports(card, probe=True)
    assert probed == [10, 11]


def test_a_frame_on_a_lease_never_falls_back_to_headless(monkeypatch):
    from picframe3.gfx import backend, backend_kms

    tried = []

    def fail(**kwargs):
        tried.append("kms")
        raise RuntimeError("no screen on this lease")

    monkeypatch.setattr(backend_kms, "KmsBackend", fail)
    r, w = os.pipe()
    try:
        monkeypatch.setenv(drm.LEASE_FD_ENV, str(r))
        with pytest.raises(RuntimeError, match="no usable display backend"):
            backend.create_backend("auto")
        assert tried == ["kms"]
        # The lease is not handed on to anything the frame starts.
        assert os.get_inheritable(r) is False
    finally:
        os.close(r)
        os.close(w)


def test_two_frames_take_turns_at_nominatim(tmp_path):
    from picframe3.media import geocode

    slot = str(tmp_path / "slot")
    assert geocode._claim_shared_slot(slot, 1.2) == 0
    wait = geocode._claim_shared_slot(slot, 1.2)
    assert 1.0 < wait <= 1.21
    third = geocode._claim_shared_slot(slot, 1.2)
    assert 2.2 < third <= 2.41


def test_only_a_frame_of_two_uses_the_shared_turn(monkeypatch):
    assert screens.geocode_slot() is None
    monkeypatch.setenv(screens.SCREEN_ENV, "2")
    assert screens.geocode_slot().endswith("nominatim-slot")


def test_the_supervisor_keeps_out_of_screen_ones_log_file(main, monkeypatch):
    from picframe3 import cli

    files = []
    monkeypatch.setattr(cli, "setup_logging", lambda level, file, journald: files.append(file))
    monkeypatch.setattr(screens, "supervise", lambda cfg, args: 143)
    cli.cmd_run(_args(main.source_path))
    assert files == [""]


def test_moving_screen_one_to_the_other_port_restarts_both(tmp_path):
    rig = Rig(tmp_path)
    rig.at(0)
    rig.main_after_restart.display.connector = "HDMI-A-2"
    rig.proc(1).code = screens.RESTART
    assert rig.at(1) == screens.RESTART
