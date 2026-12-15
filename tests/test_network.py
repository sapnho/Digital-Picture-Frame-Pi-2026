"""The network watchdog: what it takes to make it act, and what stops it.

These tests exist because the watchdog this replaces was itself the outage.
It pinged a server on the internet, restarted NetworkManager whenever a single
packet went missing, and the restart guaranteed the next check would fail too --
so one lost packet became a night of five-minute restarts that only a power
cycle ended.  Every test below pins one of the brakes that were missing:
consecutive failures, several pings per check, the cooldown, the gentle rung
before the hard one, and never counting the boot as an outage.
"""

import asyncio

import pytest

from picframe3 import network
from picframe3.network import NetworkWatch
from picframe3.network import ping as real_ping

# -- finding something to ping ---------------------------------------------

ROUTE_TABLE = (
    "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\n"
    "wlan0\t0000FEA9\t00000000\t0001\t0\t0\t1000\t0000FFFF\n"
    "wlan0\t00000000\t0101A8C0\t0003\t0\t0\t600\t00000000\n"
)


def test_the_gateway_is_read_from_the_routing_table(tmp_path, monkeypatch):
    table = tmp_path / "route"
    table.write_text(ROUTE_TABLE)
    monkeypatch.setattr("builtins.open", lambda path, **kw: table.open(**kw)
                        if path == "/proc/net/route" else open(path, **kw))
    assert network.default_route() == ("192.168.1.1", "wlan0")


def test_a_link_local_route_is_not_a_default_route(tmp_path, monkeypatch):
    """The 169.254 route has no gateway and is listed first.  Picking it would
    leave the frame pinging 0.0.0.0 for ever."""
    table = tmp_path / "route"
    table.write_text(ROUTE_TABLE.replace(
        "wlan0\t00000000\t0101A8C0\t0003\t0\t0\t600\t00000000\n", ""))
    monkeypatch.setattr("builtins.open", lambda path, **kw: table.open(**kw)
                        if path == "/proc/net/route" else open(path, **kw))
    assert network.default_route() is None


def test_no_route_file_at_all_is_not_an_error(monkeypatch):
    def missing(path, **kw):
        raise OSError("no such file")
    monkeypatch.setattr("builtins.open", missing)
    assert network.default_route() is None


# -- the machinery ----------------------------------------------------------

@pytest.fixture
def watch(monkeypatch):
    """A watcher pointed at a fixed address, with the network and the repair
    commands replaced by recorders."""
    w = NetworkWatch(target="192.168.1.1", interface="wlan0", interval=10,
                     failures=3, attempts=1, cooldown=1800, settle=0,
                     reboot_after_hours=0, reboot_if_seen_minutes=0)
    w.reachable_answers: list[bool] = []
    w.commands: list[tuple[str, ...]] = []

    async def fake_ping(host, **kw):
        return w.reachable_answers.pop(0) if w.reachable_answers else True

    async def fake_run(*argv, **kw):
        w.commands.append(argv)
        return True

    monkeypatch.setattr(network, "ping", fake_ping)
    monkeypatch.setattr(network, "_run", fake_run)
    return w


async def _checks(w, results):
    w.reachable_answers = list(results)
    for _ in results:
        await w.check_once()


async def test_one_failed_check_repairs_nothing(watch):
    await _checks(watch, [False])
    assert watch.commands == []
    assert watch.online is False


async def test_three_failed_checks_reconnect_the_device_first(watch):
    """The gentle rung: one second of downtime on one interface, rather than
    taking every connection on the machine down with NetworkManager."""
    await _checks(watch, [True])                     # the link was up once
    await _checks(watch, [False, False, False])
    assert watch.commands == [("nmcli", "device", "reconnect", "wlan0")]


async def test_the_second_round_restarts_networkmanager(watch):
    watch.cooldown = 0
    await _checks(watch, [True])
    await _checks(watch, [False, False, False, False, False, False])
    assert watch.commands[-1] == ("systemctl", "restart", "NetworkManager")


async def test_the_cooldown_is_the_safety_catch(watch):
    """The failure mode that cost a night: repair, fail, repair, fail.  Within
    the cooldown the watcher counts and complains, but keeps its hands off."""
    await _checks(watch, [True])
    await _checks(watch, [False] * 12)
    assert len(watch.commands) == 1


async def test_recovery_resets_the_ladder(watch):
    await _checks(watch, [True])
    await _checks(watch, [False, False, False])      # reconnect
    await _checks(watch, [True])
    watch._last_action_at = 0.0                      # as if the cooldown passed
    await _checks(watch, [False, False, False])
    assert watch.commands == [("nmcli", "device", "reconnect", "wlan0")] * 2


async def test_an_outage_is_measured_and_remembered(watch):
    await _checks(watch, [False, False])
    assert watch.outages == 1 and watch.online is False
    await _checks(watch, [True])
    assert watch.online is True
    assert watch.last_outage_seconds is not None
    assert watch.snapshot()["outages"] == 1


async def test_repair_off_only_watches(watch):
    watch.repair = False
    await _checks(watch, [False] * 6)
    assert watch.commands == []
    assert watch.snapshot()["repair_enabled"] is False


async def test_disabled_reports_nothing(watch):
    watch.enabled = False
    assert watch.snapshot() == {}


async def test_a_frame_with_no_route_repairs_nothing(watch, monkeypatch):
    """No default route means no gateway to ping -- and nothing sensible to
    reconnect to either.  It is recorded as an outage, not acted on."""
    watch.target = ""
    monkeypatch.setattr(network, "default_route", lambda: None)
    for _ in range(5):
        await watch.check_once()
    assert watch.commands == []
    assert watch.online is False


async def test_several_ping_runs_before_a_check_counts_as_failed(watch, monkeypatch):
    """A single lost packet is not an outage.  One answer in three is enough."""
    watch.attempts = 3
    real_sleep = asyncio.sleep                     # the waits between runs, skipped
    monkeypatch.setattr(asyncio, "sleep", lambda *a, **kw: real_sleep(0))
    watch.reachable_answers = [False, False, True]
    assert await watch.check_once() is True
    assert watch.online is True


async def test_the_first_interval_is_not_checked(watch, monkeypatch):
    """At boot the frame is up long before the network is.  A watchdog that
    counts those seconds starts its life by breaking something."""
    slept: list[float] = []

    async def fake_sleep(seconds):
        slept.append(seconds)
        raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        await watch.run()
    assert slept == [watch.interval]
    assert watch.commands == []


# -- knowing what it cannot know -------------------------------------------
# The three states the watchdog has to keep apart.  Collapsing them into one
# boolean is what turned the previous watchdog into the outage it was meant to
# prevent: a LAN that filters ICMP, and a machine without a `ping` binary, both
# read as "offline for ever", and the ladder then reconnected the radio and
# restarted NetworkManager every cooldown, all night, every night.

async def test_nothing_is_repaired_before_the_link_has_ever_been_up(watch):
    """The ICMP-filtered LAN.  Without a single successful check there is no
    evidence the link is broken rather than merely unmeasurable, so the
    watchdog reports and keeps its hands off -- however long it goes on."""
    await _checks(watch, [False] * 12)
    assert watch.commands == []
    assert watch.online is False
    assert watch.status == network.OFFLINE
    assert watch.snapshot()["ever_online"] is False


async def test_one_good_check_earns_the_right_to_repair(watch):
    await _checks(watch, [True])
    assert watch.status == network.ONLINE
    await _checks(watch, [False, False, False])
    assert watch.commands == [("nmcli", "device", "reconnect", "wlan0")]


async def test_a_missing_ping_binary_is_cannot_check_not_an_outage(watch, monkeypatch):
    """iputils is not installed.  That says nothing about the network, so the
    frame must not count it as an outage and must never repair on it."""
    async def no_ping(*a, **kw):
        raise FileNotFoundError("ping")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", no_ping)
    monkeypatch.setattr(network, "ping", real_ping)      # the real one, again
    for _ in range(6):
        await watch.check_once()
    assert watch.commands == []
    assert watch.status == network.UNMEASURABLE
    assert watch.outages == 0, "a check that could not be made is not an outage"


async def test_the_missing_ping_binary_is_said_once_not_every_minute(
        watch, monkeypatch, caplog):
    async def no_ping(*a, **kw):
        raise FileNotFoundError("ping")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", no_ping)
    monkeypatch.setattr(network, "ping", real_ping)
    with caplog.at_level("WARNING"):
        for _ in range(10):
            await watch.check_once()
    said = [r for r in caplog.records if "no 'ping' command" in r.getMessage()]
    assert len(said) == 1, "one line, not one per check — this is the SD card"


async def test_no_default_route_is_unmeasurable_and_never_repaired(watch, monkeypatch):
    watch.target = ""
    monkeypatch.setattr(network, "default_route", lambda: None)
    for _ in range(6):
        await watch.check_once()
    assert watch.commands == []
    assert watch.status == network.UNMEASURABLE


# -- what the radio already knows ------------------------------------------

PROC_WIRELESS = (
    "Inter-| sta-|   Quality        |   Discarded packets               | Missed | WE\n"
    " face | tus | link level noise |  nwid  crypt   frag  retry   misc | beacon | 22\n"
    " wlan0: 0000   58.  -52.  -256        0      0      0      0      0        0\n"
)

IW_LINK = """Connected to 3c:a6:2f:11:22:33 (on wlan0)
\tSSID: Fnaten
\tfreq: 5180
\tRX: 812345 bytes (4321 packets)
\tTX: 91234 bytes (876 packets)
\tsignal: -52 dBm
\trx bitrate: 234.0 MBit/s VHT-MCS 9 80MHz short GI VHT-NSS 2
\ttx bitrate: 195.0 MBit/s VHT-MCS 8 80MHz short GI VHT-NSS 2
"""


def _fake_proc(tmp_path, monkeypatch, text=PROC_WIRELESS):
    stats = tmp_path / "wireless"
    stats.write_text(text)
    monkeypatch.setattr("builtins.open", lambda path, **kw: stats.open(**kw)
                        if path == "/proc/net/wireless" else open(path, **kw))


def test_the_signal_is_read_from_proc(tmp_path, monkeypatch):
    _fake_proc(tmp_path, monkeypatch)
    assert network.signal_level("wlan0") == (-52.0, 58.0)


def test_another_interface_is_not_mistaken_for_this_one(tmp_path, monkeypatch):
    _fake_proc(tmp_path, monkeypatch)
    assert network.signal_level("wlan1") is None


def test_a_wired_frame_has_no_signal_to_read(tmp_path, monkeypatch):
    """Not an error and not a zero: a cable has no dBm."""
    _fake_proc(tmp_path, monkeypatch, "Inter-| sta-|   Quality\n face | tus |\n")
    assert network.signal_level("eth0") is None


def test_a_garbled_line_reports_nothing_rather_than_inventing_a_reading(
        tmp_path, monkeypatch):
    _fake_proc(tmp_path, monkeypatch, PROC_WIRELESS.replace("-52.", "n/a"))
    assert network.signal_level("wlan0") is None


@pytest.mark.parametrize("dbm,percent", [(-40, 100), (-50, 100), (-75, 50),
                                         (-100, 0), (-120, 0)])
def test_dbm_becomes_the_percentage_every_router_page_shows(dbm, percent):
    assert network.signal_percent(dbm) == percent


def test_the_bitrates_come_out_of_iw(tmp_path, monkeypatch):
    found = network._parse_iw_link(IW_LINK)
    assert found["tx_mbit"] == 195.0
    assert found["rx_mbit"] == 234.0
    assert found["frequency_mhz"] == 5180.0
    assert found["ssid"] == "Fnaten"


def test_iw_saying_nothing_useful_is_not_an_error():
    assert network._parse_iw_link("Not connected.") == {}


@pytest.mark.asyncio
async def test_a_frame_without_iw_still_reports_its_signal(tmp_path, monkeypatch):
    """The missing binary is the ``ping`` case again: what can be measured is
    reported, what cannot is absent rather than nought."""
    _fake_proc(tmp_path, monkeypatch)
    monkeypatch.setattr(network, "is_wireless", lambda iface: True)
    monkeypatch.setattr(network, "_output", _never_installed)
    details = await network.link_details("wlan0")
    assert details["signal_dbm"] == -52
    assert details["link_kind"] == "wifi"
    assert "link_mbit" not in details


@pytest.mark.asyncio
async def test_speed_signal_and_band_reach_the_snapshot(tmp_path, monkeypatch):
    _fake_proc(tmp_path, monkeypatch)
    monkeypatch.setattr(network, "is_wireless", lambda iface: True)

    async def iw(*argv, **kw):
        return IW_LINK

    monkeypatch.setattr(network, "_output", iw)
    details = await network.link_details("wlan0")
    assert details["link_mbit"] == 195.0
    assert details["band"] == "5 GHz"
    assert details["signal_percent"] == 96


@pytest.mark.asyncio
async def test_no_interface_means_no_reading_and_no_subprocess(monkeypatch):
    monkeypatch.setattr(network, "_output", _never_called)
    assert await network.link_details("") == {}


async def _never_installed(*argv, **kw):
    return None


async def _never_called(*argv, **kw):
    raise AssertionError("nothing should have been run")


# -- the last resort: restart the Pi ---------------------------------------

async def _lost(w, hours):
    """The link was up once, then went; the outage is `hours` old."""
    await _checks(w, [True])
    await _checks(w, [False])
    w._offline_since -= hours * 3600


@pytest.fixture
def long_uptime(monkeypatch):
    monkeypatch.setattr(NetworkWatch, "_uptime", staticmethod(lambda: 10 * 3600.0))


async def test_the_restart_can_be_switched_off_altogether(watch, long_uptime):
    await _lost(watch, 72)
    await _checks(watch, [False])
    assert ("systemctl", "reboot") not in watch.commands


async def test_a_long_enough_outage_ends_in_a_restart(watch, long_uptime):
    watch.reboot_after_hours = 6
    await _lost(watch, 7)
    await _checks(watch, [False])
    assert watch.commands[-1] == ("systemctl", "reboot")
    assert watch.last_action == "restart the Pi"


async def test_a_shorter_outage_is_left_alone(watch, long_uptime):
    """A Wi-Fi that is switched off for the night is not a fault."""
    watch.reboot_after_hours = 12
    await _lost(watch, 8)
    await _checks(watch, [False])
    assert ("systemctl", "reboot") not in watch.commands


async def test_a_wifi_that_is_off_is_reconnected_gently_and_never_restarted_early(
        watch, long_uptime, monkeypatch):
    """No route is what a Wi-Fi switched off for the night looks like."""
    watch.reboot_after_hours = 12
    watch.cooldown = 0
    await _checks(watch, [True])
    watch.target = ""
    monkeypatch.setattr(network, "default_route", lambda: None)
    for _ in range(9):
        await watch.check_once()                   # the link goes: no route
    watch._offline_since -= 8 * 3600
    for _ in range(3):
        await watch.check_once()
    assert ("systemctl", "reboot") not in watch.commands     # eight hours of night
    assert ("systemctl", "restart", "NetworkManager") not in watch.commands
    assert ("nmcli", "device", "reconnect", "wlan0") in watch.commands
    watch._offline_since -= 5 * 3600
    await watch.check_once()                       # thirteen hours: that is a fault
    assert watch.commands[-1] == ("systemctl", "reboot")


async def test_nothing_restarts_a_pi_that_has_just_booted(watch, monkeypatch):
    monkeypatch.setattr(NetworkWatch, "_uptime", staticmethod(lambda: 600.0))
    watch.reboot_after_hours = 1
    await _lost(watch, 5)
    await _checks(watch, [False])
    assert ("systemctl", "reboot") not in watch.commands


async def test_a_network_that_never_came_up_cannot_cause_a_restart_loop(watch, long_uptime):
    """No router, or a router that is off: the link has not been up since the
    frame started, so there is nothing to restart for."""
    watch.reboot_after_hours = 1
    await _checks(watch, [False])
    watch._offline_since -= 5 * 3600
    await _checks(watch, [False, False])
    assert watch.commands == []


async def test_repair_off_means_no_restart_either(watch, long_uptime):
    watch.reboot_after_hours = 1
    watch.repair = False
    await _lost(watch, 5)
    await _checks(watch, [False])
    assert watch.commands == []


async def test_a_refused_restart_is_not_asked_for_every_minute(watch, long_uptime,
                                                               monkeypatch):
    asked = []

    async def refuse(*argv, **kw):
        asked.append(argv)
        return False

    monkeypatch.setattr(network, "_run", refuse)
    watch.reboot_after_hours = 1
    await _lost(watch, 5)
    await _checks(watch, [False, False, False])
    assert asked.count(("systemctl", "reboot")) == 1


async def test_the_setting_is_part_of_the_snapshot(watch):
    watch.reboot_after_hours = 12
    await _checks(watch, [True])
    assert watch.snapshot()["reboot_after_hours"] == 12


# -- seen but not joined: the router is up and the frame's radio is the problem

@pytest.fixture
def scan(monkeypatch):
    """What the radio can see; `scan.answer` is True, False or None (cannot ask)."""
    class Scan:
        answer: bool | None = True
        asked = 0
    s = Scan()

    async def fake(ssid, iface):
        s.asked += 1
        return s.answer

    monkeypatch.setattr(network, "sees_network", fake)
    return s


async def test_a_frame_that_sees_its_wifi_but_cannot_join_it_restarts_within_the_hour(
        watch, long_uptime, scan):
    watch.reboot_if_seen_minutes = 60
    watch._last_ssid = "Home"
    await _lost(watch, 2 / 3)                       # forty minutes
    await _checks(watch, [False])
    assert ("systemctl", "reboot") not in watch.commands
    watch._offline_since -= 1200                    # and twenty more
    await _checks(watch, [False])
    assert watch.commands[-1] == ("systemctl", "reboot")


async def test_a_router_that_is_off_is_waited_for_however_long_it_takes(
        watch, long_uptime, scan):
    scan.answer = False                             # the network is not there
    watch.reboot_if_seen_minutes = 60
    watch._last_ssid = "Home"
    await _lost(watch, 9)
    await _checks(watch, [False])
    assert ("systemctl", "reboot") not in watch.commands


async def test_a_scan_that_cannot_be_made_is_not_an_answer(watch, long_uptime, scan):
    scan.answer = None
    watch.reboot_if_seen_minutes = 60
    watch._last_ssid = "Home"
    await _lost(watch, 3)
    await _checks(watch, [False])
    assert ("systemctl", "reboot") not in watch.commands


async def test_the_backstop_still_catches_a_radio_that_cannot_scan(watch, long_uptime, scan):
    scan.answer = None
    watch.reboot_if_seen_minutes = 60
    watch.reboot_after_hours = 12
    watch._last_ssid = "Home"
    await _lost(watch, 13)
    await _checks(watch, [False])
    assert watch.commands[-1] == ("systemctl", "reboot")


async def test_the_radio_is_not_scanned_every_minute(watch, long_uptime, scan):
    scan.answer = False
    watch.reboot_if_seen_minutes = 60
    watch._last_ssid = "Home"
    await _lost(watch, 2)
    await _checks(watch, [False] * 6)
    assert scan.asked == 1


async def test_the_network_name_is_remembered_from_the_link(watch, monkeypatch):
    async def link(iface):
        return {"link_kind": "wifi", "ssid": "Hundertwasserhaus"}

    monkeypatch.setattr(network, "link_details", link)
    await _checks(watch, [True])
    assert watch._last_ssid == "Hundertwasserhaus"


async def test_the_scan_asks_nmcli_for_a_fresh_list(monkeypatch):
    seen = []

    async def output(*argv, **kw):
        seen.append(argv)
        return "Other\nHundertwasserhaus\nA\\:B\n"

    monkeypatch.setattr(network, "_output", output)
    assert await network.sees_network("Hundertwasserhaus", "wlan0") is True
    assert "--rescan" in seen[0] and "yes" in seen[0] and "wlan0" in seen[0]
    assert await network.sees_network("A:B", "wlan0") is True       # the colon is escaped
    assert await network.sees_network("Gone", "wlan0") is False


async def test_a_scan_that_fails_says_nothing_either_way(monkeypatch):
    async def output(*argv, **kw):
        return None

    monkeypatch.setattr(network, "_output", output)
    assert await network.sees_network("Home", "wlan0") is None
    assert await network.sees_network("", "wlan0") is None
    assert await network.sees_network("Home", "") is None


async def test_the_polkit_rule_lets_the_frame_scan():
    from pathlib import Path
    rule = (Path(__file__).resolve().parents[1] / "packaging"
            / "50-picframe3-network.rules").read_text()
    assert "org.freedesktop.NetworkManager.wifi.scan" in rule
