"""Two screens on one Raspberry Pi, each with a slideshow of its own.

A Pi 5 has two HDMI ports, and both belong to the same display card.  A frame
drives its screen by becoming the card's *DRM master*, and only one program
can be that at a time -- so a second ``picframe3 run`` for the other port
cannot set its screen, and two screens used to mean two Pis (issue #20).

Linux has an answer built for exactly this: the master can hand out a
*lease*, a handle that owns only some of the card's outputs and that the
program holding it uses as if it were a card of its own.  So with
``display.second_screen`` on, ``picframe3 run`` does not show pictures
itself.  It takes the card, leases one HDMI port to each of two ordinary
picframe3 processes and looks after them:

* **screen 1** runs on the frame's own settings, exactly as a frame with one
  screen does;
* **screen 2** runs on ``screen2.yaml`` beside them, made from screen 1's
  settings the first time, with its own web page one port up, its own index
  and its own trash.  It can show the same pictures or other ones.

Everything else in picframe3 is unchanged and knows nothing of this: each
process is a whole frame with one screen.  What only one program on the Pi
should do -- Syncthing, mail, the network watchdog, the keyboard, touch and
GPIO buttons, the motion sensor and the daily update check -- stays with
screen 1, and screen 2 refuses those settings.

The process in the middle is kept small on purpose, because both screens
depend on it: if it ended, the kernel would take both leases back.  It has
no GL, no pictures and no network; it deals out ports, starts the two frames
and starts one again when it ends:

* a frame that exits for a restart (the Restart button, a setting that needs
  one) is started again a second later on a fresh lease.  When it is screen
  1 and the second screen has been switched off meanwhile, everything stops
  and systemd starts one ordinary frame instead;
* a frame that stops with ``quit`` (or powers the Pi off) stays stopped;
* a frame that crashes is started again after five seconds, and given up on
  after ten crashes in five minutes, so a broken second screen cannot take
  the first one with it.

The systemd unit, the Update button and the setup are the same as for one
screen: the unit still runs ``picframe3 run``, and restarting it restarts
both screens.
"""

from __future__ import annotations

import collections
import logging
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from .config import Config

_log = logging.getLogger(__name__)

#: Set on each frame this module starts: which screen it is (1 or 2).
SCREEN_ENV = "PICFRAME3_SCREEN"
#: Screen 1's config file, so screen 2 can keep clear of what screen 1 uses.
MAIN_CONFIG_ENV = "PICFRAME3_MAIN_CONFIG"

SECOND_CONFIG_NAME = "screen2.yaml"
#: Screen 2's index, trash and place-name cache.
SECOND_STATE_DIR = "~/.local/share/picframe3/screen2"

#: What only one frame on the Pi may do, so only screen 1 does it.
SCREEN_ONE_SECTIONS = frozenset({"sync", "mail", "network", "motion", "input"})
SCREEN_ONE_KEYS = frozenset({"updates.check", "display.second_screen"})

#: The exit status of ``quit`` and of a power-off (cli.QUIT_EXIT_CODE).
QUIT = 143
#: A frame that exits 0 is asking to be started again (cli._restart).
RESTART = 0

#: Seconds before a frame is started again.
RESTART_DELAY = 1.0
CRASH_DELAY = 5.0
#: Crashes within the window after which a screen is given up on.  The same
#: numbers as the unit's StartLimitBurst and StartLimitIntervalSec.
CRASH_LIMIT = 10
CRASH_WINDOW = 300.0
#: How often a screen with no monitor connected looks again.
PORT_POLL = 10.0
#: How long the frames get to stop before they are killed.
STOP_TIMEOUT = 20.0


# --------------------------------------------------------------------------
# Which screen this process is
# --------------------------------------------------------------------------

def screen_number() -> int:
    """1 or 2 in a frame started by the supervisor, 0 in an ordinary frame."""
    try:
        return int(os.environ.get(SCREEN_ENV, "0") or 0)
    except ValueError:
        return 0


def ready_name(number: int) -> str:
    """The file a frame of two writes when it is up, for the supervisor."""
    return f"running-screen{number}"


def geocode_slot() -> str | None:
    """The file both screens take turns at Nominatim through, or None."""
    if not screen_number():
        return None
    return os.path.expanduser("~/.cache/picframe3/nominatim-slot")


def screen_one_only(key: str) -> bool:
    return key.split(".", 1)[0] in SCREEN_ONE_SECTIONS or key in SCREEN_ONE_KEYS


def refusal(key: str) -> str | None:
    """Why this frame will not take this setting, or None if it will."""
    if screen_number() == 2 and screen_one_only(key):
        return "screen 2 leaves this to screen 1; change it on screen 1's page"
    return None


# --------------------------------------------------------------------------
# Screen 2's settings
# --------------------------------------------------------------------------

def second_config_path(main: Config) -> str:
    """Where screen 2's settings live: beside screen 1's, if that can be written."""
    base = os.path.dirname(os.path.expanduser(main.source_path or "")) if main.source_path else ""
    if base and os.access(base, os.W_OK):
        return os.path.join(base, SECOND_CONFIG_NAME)
    return os.path.expanduser(os.path.join("~/.config/picframe3", SECOND_CONFIG_NAME))


def _same_file(a: str, b: str) -> bool:
    if not a or not b:
        return False
    return os.path.realpath(os.path.expanduser(a)) == os.path.realpath(os.path.expanduser(b))


def _suffixed(path: str, suffix: str) -> str:
    root, ext = os.path.splitext(path)
    return f"{root}{suffix}{ext}"


def enforce(cfg: Config, main: Config) -> list[str]:
    """Make screen 2's settings safe to run beside screen 1's.

    Applied every time screen 2 starts or re-reads its file, whatever the file
    says, so a hand-edited ``screen2.yaml`` cannot have two frames fighting
    over the network, the buttons or one index.  Returns what was changed.
    """
    changed: list[str] = []

    def put(key: str, value) -> None:
        if cfg.get(key) != value:
            cfg.set(key, value)
            changed.append(key)

    for key in ("sync.enabled", "mail.enabled", "network.enabled", "motion.enabled",
                "updates.check", "display.second_screen",
                "input.keyboard", "input.touch", "input.mouse"):
        put(key, False)
    if cfg.input.gpio_buttons:
        cfg.input.gpio_buttons = {}
        changed.append("input.gpio_buttons")

    if cfg.http.port == main.http.port:
        cfg.http.port = main.http.port + 1
        changed.append("http.port")
    state = SECOND_STATE_DIR
    for key, name in (("library.database", "library.db3"),
                      ("library.deleted_folder", "deleted"),
                      ("geo.cache", "geocache.db3")):
        if _same_file(str(cfg.get(key)), str(main.get(key))):
            cfg.set(key, f"{state}/{name}")
            changed.append(key)
    if cfg.mqtt.enabled and main.mqtt.enabled:
        if cfg.mqtt.device_id == main.mqtt.device_id:
            cfg.mqtt.device_id = f"{main.mqtt.device_id}_2"
            changed.append("mqtt.device_id")
        if cfg.mqtt.topic_prefix == main.mqtt.topic_prefix:
            cfg.mqtt.topic_prefix = f"{main.mqtt.topic_prefix}_2"
            changed.append("mqtt.topic_prefix")
    if cfg.logging.file and _same_file(cfg.logging.file, main.logging.file):
        cfg.logging.file = _suffixed(cfg.logging.file, "-2")
        changed.append("logging.file")
    return changed


def make_second_config(main: Config) -> Config:
    """Screen 2's settings, the first time: screen 1's, with its own places."""
    two = Config.from_dict(main.as_dict())
    two.display.device = None
    two.display.connector = None
    two.http.port = main.http.port + 1
    two.library.database = f"{SECOND_STATE_DIR}/library.db3"
    two.library.deleted_folder = f"{SECOND_STATE_DIR}/deleted"
    two.geo.cache = f"{SECOND_STATE_DIR}/geocache.db3"
    # Ready for Home Assistant as a device of its own, but not switched on:
    # two frames under one name would be one device flickering between two.
    two.mqtt.enabled = False
    two.mqtt.device_id = f"{main.mqtt.device_id}_2"
    two.mqtt.device_name = f"{main.mqtt.device_name} 2"
    two.mqtt.topic_prefix = f"{main.mqtt.topic_prefix}_2"
    two.mcp.enabled = False
    # The mailbox is screen 1's alone; screen 2 never needs its password.
    two.mail.host = two.mail.username = two.mail.password = ""
    # Both frames would play into the same sound output.
    two.slideshow.video_mute = True
    if main.logging.file:
        two.logging.file = _suffixed(main.logging.file, "-2")
    enforce(two, main)
    return two


def load_second_config(main: Config, path: str | None = None) -> str:
    """Screen 2's config file, written from screen 1's if there is none yet."""
    path = path or second_config_path(main)
    if not os.path.exists(path):
        two = make_second_config(main)
        two.save(path)
        _log.info("screen 2: new settings in %s, made from screen 1's "
                  "(web page on port %d)", path, two.http.port)
    return path


_port_cache: dict[str, tuple[float, int | None]] = {}


def _web_port(path: str) -> int | None:
    """The web port written in a config file, read quietly and remembered."""
    try:
        stamp = os.stat(path).st_mtime
    except OSError:
        return None
    cached = _port_cache.get(path)
    if cached and cached[0] == stamp:
        return cached[1]
    port: int | None
    try:
        import yaml

        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        port = int(((data.get("http") or {}).get("port")) or Config().http.port)
    except Exception:
        port = None
    _port_cache[path] = (stamp, port)
    return port


def second_port(main: Config) -> int:
    """Screen 2's web port, for screen 1's settings page to point at."""
    port = _web_port(second_config_path(main))
    if not port or port == main.http.port:
        return main.http.port + 1          # what ``enforce`` makes of it
    return port


def other_port(cfg: Config) -> int | None:
    """The web port of the other screen's page, for a link between the two."""
    number = screen_number()
    if number == 1:
        return second_port(cfg)
    if number == 2:
        return _web_port(os.environ.get(MAIN_CONFIG_ENV, ""))
    return None


# --------------------------------------------------------------------------
# The card: which HDMI ports are there
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Port:
    """A connected monitor and the display pipeline (CRTC) it can have."""

    name: str
    connector_id: int
    crtc_id: int


def plan_ports(dev, busy: set[int] | frozenset[int] = frozenset(),
               leased: set[str] | frozenset[str] = frozenset(), *,
               probe: bool = False) -> list[Port]:
    """Every connected monitor, each with a pipeline nobody else is using.

    ``DrmDevice.outputs`` may give two monitors the same pipeline, which is
    right when only one of them is going to be used.  Here each needs its
    own, so they are dealt out one by one -- the one a monitor is already
    using first.  What is leased to a running frame is left out altogether:
    its pipeline (``busy``) and its port (``leased``), which the card still
    lists as connected.

    Only ``probe`` makes the kernel look at the monitors again (it reads every
    EDID, the one on screen included).  The look every ten seconds for a
    second monitor takes the state the kernel already has, which it keeps up
    to date from the HDMI hot-plug signal.
    """
    from .gfx import drm

    lib = drm.lib
    res = lib.drmModeGetResources(dev.fd)
    if not res:
        raise RuntimeError(f"cannot read the outputs of {dev.path}")
    ports: list[Port] = []
    taken = set(busy)
    try:
        r = res.contents
        crtcs = [r.crtcs[i] for i in range(r.count_crtcs)]
        for i in range(r.count_connectors):
            get = lib.drmModeGetConnector if probe else lib.drmModeGetConnectorCurrent
            cptr = get(dev.fd, r.connectors[i])
            if not cptr:
                continue
            try:
                c = cptr.contents
                if c.connection != drm.DRM_MODE_CONNECTED or c.count_modes == 0:
                    continue
                if c.name in leased:
                    continue
                preferred: list[int] = []
                possible: list[int] = []
                encoders = [c.encoder_id] if c.encoder_id else []
                encoders += [c.encoders[j] for j in range(c.count_encoders)]
                for enc_id in encoders:
                    eptr = lib.drmModeGetEncoder(dev.fd, enc_id)
                    if not eptr:
                        continue
                    try:
                        e = eptr.contents
                        if e.crtc_id:
                            preferred.append(e.crtc_id)
                        possible += [crtcs[k] for k in range(len(crtcs))
                                     if e.possible_crtcs & (1 << k)]
                    finally:
                        lib.drmModeFreeEncoder(eptr)
                crtc = next((x for x in preferred + possible if x not in taken), None)
                if crtc is None:
                    _log.warning("%s has no free display pipeline", c.name)
                    continue
                taken.add(crtc)
                ports.append(Port(c.name, c.connector_id, crtc))
            finally:
                lib.drmModeFreeConnector(cptr)
    finally:
        lib.drmModeFreeResources(res)
    return ports


# --------------------------------------------------------------------------
# The supervisor
# --------------------------------------------------------------------------

@dataclass
class Screen:
    number: int
    config_path: str
    #: The HDMI port this screen has, by name (see ``pinned_ports``).
    port_name: str | None = None
    #: The pipeline leased to it while its frame runs.
    crtc_id: int | None = None
    process: subprocess.Popen | None = None
    next_start: float = 0.0
    #: Stopped with quit or a power-off: stays stopped.
    stopped: bool = False
    #: Crashed too often: left dark, with a line in the journal.
    given_up: bool = False
    crashes: collections.deque = field(default_factory=collections.deque)
    waiting_said: bool = False

    @property
    def done(self) -> bool:
        return self.stopped or self.given_up

    @property
    def running(self) -> bool:
        return self.process is not None


class SingleScreen(Exception):
    """Two screens cannot be done here; the frame should run as one."""


def pinned_ports(preferred: str | None) -> tuple[str, str]:
    """Which HDMI port each screen has, fixed from the settings.

    Fixed, and not "whichever is connected first": a television in standby
    often drops off the HDMI bus, and a frame that started while it slept
    would otherwise put screen 1's pictures, settings and web page on the
    other monitor until the next restart.  Each screen waits for its own.
    """
    one = (preferred or "HDMI-A-1").strip() or "HDMI-A-1"
    two = "HDMI-A-1" if one.upper() == "HDMI-A-2" else "HDMI-A-2"
    return one, two


class Supervisor:
    """Deals out the HDMI ports and keeps a frame running on each.

    The hardware and the processes come in from outside (``ports``,
    ``lease``, ``spawn``, ``ready``, ``announce``), so everything this decides
    can be tried without a Pi.
    """

    def __init__(self, main: Config, screens: list[Screen], *,
                 ports: Callable[..., list[Port]],
                 lease: Callable[[Port], int],
                 spawn: Callable[[Screen, int], subprocess.Popen],
                 reload_main: Callable[[], Config | None] | None = None,
                 ready: Callable[[Screen], bool] | None = None,
                 announce: Callable[[], None] | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep,
                 preferred: str | None = None):
        self.main = main
        self.screens = screens
        self._ports = ports
        self._lease = lease
        self._spawn = spawn
        self._reload_main = reload_main or (lambda: None)
        self._ready = ready or (lambda screen: True)
        self._announce = announce or (lambda: None)
        self._clock = clock
        self._sleep = sleep
        for screen, name in zip(self.screens, pinned_ports(preferred), strict=False):
            if screen.port_name is None:
                screen.port_name = name
        self.stop_requested = False
        self.announced = False

    # -- ports ---------------------------------------------------------------
    def _busy(self, besides: Screen) -> tuple[set[int], set[str]]:
        """The pipelines and ports leased to the other screens' frames."""
        running = [s for s in self.screens
                   if s is not besides and s.running and s.crtc_id is not None]
        return ({s.crtc_id for s in running},
                {s.port_name for s in running if s.port_name})

    def _port_for(self, screen: Screen) -> Port | None:
        try:
            ports = self._ports(*self._busy(screen))
        except Exception as exc:
            # A card that cannot be read this moment is a screen that waits,
            # never a supervisor that falls over and takes both screens.
            _log.warning("could not read the monitors: %s", exc)
            return None
        want = (screen.port_name or "").lower()
        return next((p for p in ports if p.name.lower() == want), None)

    def any_monitor(self) -> bool:
        """Whether a monitor is connected to either screen's port, looked at
        properly (a probe), once at the start."""
        try:
            ports = self._ports(set(), set(), probe=True)
        except Exception as exc:
            _log.warning("could not read the monitors: %s", exc)
            return False
        names = {(s.port_name or "").lower() for s in self.screens}
        return any(p.name.lower() in names for p in ports)

    # -- starting --------------------------------------------------------------
    def start(self, screen: Screen, now: float) -> bool:
        port = self._port_for(screen)
        if port is None:
            if not screen.waiting_said:
                _log.info("screen %d: waiting for a monitor on %s",
                          screen.number, screen.port_name)
                screen.waiting_said = True
            screen.next_start = now + PORT_POLL
            return False
        screen.waiting_said = False
        screen.port_name = port.name         # as the card spells it
        try:
            fd = self._lease(port)
        except OSError as exc:
            _log.error("screen %d: could not lease %s: %s", screen.number, port.name, exc)
            self._crashed(screen, now)
            return False
        try:
            screen.process = self._spawn(screen, fd)
        except OSError as exc:
            _log.error("screen %d: could not start: %s", screen.number, exc)
            self._crashed(screen, now)
            return False
        finally:
            os.close(fd)             # the frame has its own copy now
        screen.crtc_id = port.crtc_id
        _log.info("screen %d: started on %s (pid %d)", screen.number, port.name,
                  screen.process.pid)
        return True

    def _crashed(self, screen: Screen, now: float) -> None:
        screen.crashes.append(now)
        while screen.crashes and now - screen.crashes[0] > CRASH_WINDOW:
            screen.crashes.popleft()
        if len(screen.crashes) >= CRASH_LIMIT:
            screen.given_up = True
            _log.error("screen %d stopped %d times in %d minutes; it stays dark "
                       "until picframe3 is restarted. The lines above say why.",
                       screen.number, len(screen.crashes), int(CRASH_WINDOW // 60))
        else:
            screen.next_start = now + CRASH_DELAY

    # -- the Update button's question: is it up? -------------------------------
    def _maybe_announce(self) -> None:
        """Say "this version is running" once every screen that can run does.

        The Update button's helper waits for that before it calls an update a
        success, and puts the old version back if it never comes.  A screen
        still starting or starting again after a crash holds it back; a
        screen with no monitor does not, because it may never get one.  A
        screen given up on holds it back for good, so a version that cannot
        draw on one of the two screens is rolled back.
        """
        if self.announced:
            return
        if any(s.given_up for s in self.screens):
            return
        running = [s for s in self.screens if s.process is not None]
        if not running:
            return
        pending = [s for s in self.screens
                   if s.process is None and not s.done and not s.waiting_said]
        if pending or not all(self._ready(s) for s in running):
            return
        self.announced = True
        self._announce()

    # -- one look at everything --------------------------------------------------
    def step(self) -> int | None:
        """Look after the screens once.  An exit status when it is all over."""
        now = self._clock()
        for screen in self.screens:
            if screen.process is not None:
                code = screen.process.poll()
                if code is None:
                    continue
                screen.process = None
                screen.crtc_id = None
                outcome = self._ended(screen, code, now)
                if outcome is not None:
                    return outcome
            if (not screen.done and screen.process is None and now >= screen.next_start
                    and not self.stop_requested):
                # Never during a stop: systemd stops every process of the
                # unit at once, and a frame that ends first must not be
                # started again in the moment before this one hears of it.
                self.start(screen, now)
        if all(s.done for s in self.screens):
            if any(s.given_up for s in self.screens):
                return 1
            return QUIT
        self._maybe_announce()
        return None

    def _ended(self, screen: Screen, code: int, now: float) -> int | None:
        if code == QUIT:
            if screen.number == 1:
                # Quit and power off mean the frame, not one of its screens:
                # the unit's RestartPreventExitStatus keys off this.
                _log.info("screen 1 stopped; stopping the frame")
                screen.stopped = True
                return QUIT
            _log.info("screen %d stopped", screen.number)
            screen.stopped = True
            return None
        if code == RESTART:
            if screen.number == 1:
                fresh = self._reload_main()
                if fresh is not None and not fresh.display.second_screen:
                    _log.info("the second screen has been switched off; "
                              "restarting as a frame with one screen")
                    return RESTART
                if fresh is not None and (pinned_ports(fresh.display.connector)[0].lower()
                                          != pinned_ports(self.main.display.connector)[0].lower()):
                    # The ports are dealt out at the start, so a change of
                    # which one is screen 1 restarts both.
                    _log.info("screen 1 moves to %s; restarting both screens",
                              fresh.display.connector)
                    return RESTART
                if fresh is not None:
                    self.main = fresh
            _log.info("screen %d: restarting", screen.number)
            screen.next_start = now + RESTART_DELAY
            return None
        _log.warning("screen %d ended with status %d; starting it again", screen.number, code)
        self._crashed(screen, now)
        return None

    def stop_all(self) -> None:
        running = [s for s in self.screens if s.process is not None]
        for screen in running:
            try:
                screen.process.send_signal(signal.SIGTERM)
            except OSError:
                pass
        deadline = self._clock() + STOP_TIMEOUT
        for screen in running:
            try:
                screen.process.wait(timeout=max(0.1, deadline - self._clock()))
            except subprocess.TimeoutExpired:
                _log.warning("screen %d did not stop; killing it", screen.number)
                screen.process.kill()
                screen.process.wait()
            screen.process = None

    def run(self, poll: float = 0.5) -> int:
        if not self.any_monitor():
            # No monitor at all: the same as a frame with one screen would
            # find, and it says so in the same words.
            raise SingleScreen("no monitor is connected")
        _log.info("two screens: %s", ", ".join(
            f"screen {s.number} on {s.port_name}" for s in self.screens))
        try:
            while not self.stop_requested:
                outcome = self.step()
                if outcome is not None:
                    return outcome
                self._sleep(poll)
            return 0
        finally:
            self.stop_all()


# --------------------------------------------------------------------------
# Putting it together
# --------------------------------------------------------------------------

def _frame_command(config_path: str, args) -> list[str]:
    cmd = [sys.executable, "-m", "picframe3", "-c", config_path]
    if getattr(args, "log_level", None):
        cmd += ["-v", args.log_level]
    # No --backend: it would show on the settings page and go into the file
    # with the next save.  The lease in the environment is what puts the
    # frame on its screen.
    cmd.append("run")
    for folder in getattr(args, "folder", None) or []:
        cmd += ["--folder", folder]
    if getattr(args, "interval", None):
        cmd += ["--interval", str(args.interval)]
    if getattr(args, "no_http", False):
        cmd.append("--no-http")
    return cmd


def supervise(main: Config, args) -> int:
    """Run the frame on two screens.

    Raises :class:`SingleScreen` when that cannot be done here -- the card
    cannot be opened or shared, or no monitor is connected at all -- before
    anything is on screen, so the caller can run an ordinary frame instead,
    which then says what is wrong in its usual words.
    """
    from . import __version__, updates
    from .gfx import drm

    if main.display.backend == "headless":
        raise SingleScreen("the headless backend has no screens to share")
    if drm.lease_fd_from_env() is not None or screen_number():
        raise SingleScreen("already one of two screens")

    main_path = os.path.expanduser(main.source_path or "")
    if not main_path or not os.path.exists(main_path):
        # Screen 1 has to be able to read the same settings as this process.
        main_path = main.save(main_path or None)
    second_path = load_second_config(main)

    try:
        dev = drm.DrmDevice(main.display.device)
    except OSError as exc:
        raise SingleScreen(f"cannot open the display card: {exc}") from exc
    try:
        dev.become_master()
    except PermissionError as exc:
        dev.close()
        raise SingleScreen(str(exc)) from exc

    def ports(busy: set[int], leased: set[str], probe: bool = False) -> list[Port]:
        return plan_ports(dev, busy, leased, probe=probe)

    def lease(port: Port) -> int:
        return dev.create_lease([port.connector_id, port.crtc_id])

    def spawn(screen: Screen, fd: int) -> subprocess.Popen:
        env = dict(os.environ)
        env[drm.LEASE_FD_ENV] = str(fd)
        env[SCREEN_ENV] = str(screen.number)
        env[MAIN_CONFIG_ENV] = main_path
        return subprocess.Popen(_frame_command(screen.config_path, args),
                                pass_fds=[fd], env=env)

    def reload_main() -> Config | None:
        try:
            return Config.from_file(main_path)
        except Exception as exc:
            _log.warning("could not read %s again: %s", main_path, exc)
            return None

    def ready(screen: Screen) -> bool:
        return screen.process is not None and updates.is_running(
            __version__, screen.process.pid, name=ready_name(screen.number))

    def announce() -> None:
        updates.mark_running(__version__, os.getpid())

    # The leases are tried before anything is promised: a kernel or libdrm
    # without them means one screen, said once, rather than two that never
    # come up.
    try:
        found = plan_ports(dev, probe=True)
        if found:
            os.close(lease(found[0]))
    except (OSError, RuntimeError) as exc:
        dev.drop_master()
        dev.close()
        raise SingleScreen(f"this Pi cannot share its display card ({exc})") from exc

    sup = Supervisor(
        main,
        [Screen(1, main_path), Screen(2, second_path)],
        ports=ports, lease=lease, spawn=spawn, reload_main=reload_main,
        ready=ready, announce=announce, preferred=main.display.connector,
    )

    def stop(*_):
        sup.stop_requested = True

    old = {sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        return sup.run()
    finally:
        for sig, handler in old.items():
            signal.signal(sig, handler)
        try:
            dev.drop_master()
        finally:
            dev.close()
