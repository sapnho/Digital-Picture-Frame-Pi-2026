"""The application: wiring, the render loop, and the slideshow state machine."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import socket
import time
from datetime import datetime
from typing import Any

from . import __version__, backup, phone, screens, uischema, usb
from . import settings as settings_module
from .config import Config, set_time_locale
from .control.power import BacklightControl, PowerSchedule
from .events import Action, Bus, Command, State
from .gfx import Renderer, create_backend, transitions
from .gfx import overlays as overlay_builders
from .gfx.textstyle import TextStyle
from .health import Health, serial_number
from .install import install_hint
from .library.ai_tags import AiTags
from .library.db import Library, Record
from .library.digest import file_digest
from .library.playlist import ANY_OTHER, ORDER_STATE_KEY, Filters, Playlist, starting_order
from .library.removed import JOURNAL_NAME, RemovalLog, free_path
from .library.scanner import Scanner
from .mail import MailWatch
from .media import PrepareOptions, SlideLoader
from .media import geocode as geocode_module
from .media.geocode import Geocoder
from .media.mat import MatStyle
from .network import NetworkWatch
from .settings import ConfigApplier
from .slideshow import SlideshowController
from .updates import UpdateCheck, mark_running

_log = logging.getLogger(__name__)

#: The least a picture stays up after the slideshow is resumed.
RESUME_MIN_SECONDS = 3.0
#: Once the screen is on, the motion sensor leaves it on at least this long.
#: Waking is a full modeset and the television has to find the HDMI signal
#: again; a panel cycling every forty seconds looks broken and wears the set.
MOTION_MIN_ON_SECONDS = 120.0
#: After the screen goes off, the sensor waits this long before it may wake it
#: again, so the person who just left does not switch it straight back on.
MOTION_REARM_SECONDS = 10.0
#: How often the frame looks whether a USB stick has come or gone
#: (``library.usb_stick``).
USB_CHECK_SECONDS = 2.0


def _encode_png(pixels) -> bytes:
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.fromarray(pixels, "RGBA").convert("RGB").save(buf, "PNG", compress_level=3)
    return buf.getvalue()

class PicFrame:
    def __init__(self, config: Config):
        self.config = config
        self.bus = Bus()
        self.started = time.monotonic()
        self._hostname = socket.gethostname().split(".")[0]
        self._stop = asyncio.Event()

        self.backend = None
        self.renderer: Renderer | None = None
        self.library: Library | None = None
        self.removals: RemovalLog | None = None
        self.scanner: Scanner | None = None
        self.playlist: Playlist | None = None
        self.loader: SlideLoader | None = None
        self.geocoder: Geocoder | None = None
        self.video = None
        self.backlight = BacklightControl()
        self.power = PowerSchedule(config.power.schedule, config.power.dim_schedule)
        self.health = Health(
            interval=config.health.interval,
            disk_path=self._health_disk_path(),
            enabled=config.health.enabled,
        )
        self.updates = UpdateCheck(enabled=config.updates.check)
        #: Photographs by mail.  Reads ``self.config`` on every pass, so a
        #: reloaded configuration reaches it without being handed over.
        self.mail = MailWatch(lambda: self.config, on_saved=self._mail_arrived)
        self.network = NetworkWatch(
            enabled=config.network.enabled,
            target=config.network.target,
            interface=config.network.interface,
            interval=config.network.interval,
            failures=config.network.failures,
            attempts=config.network.attempts,
            timeout=config.network.timeout,
            cooldown=config.network.cooldown,
            settle=config.network.settle,
            repair=config.network.repair,
            reboot_after_hours=config.network.reboot_after_hours,
            reboot_if_seen_minutes=config.network.reboot_if_seen_minutes,
        )

        #: What is on screen and when it changes.  See picframe3.slideshow.
        self.slideshow = SlideshowController(self)
        #: How a changed setting reaches the running frame.  See
        #: picframe3.settings.
        self.applier = ConfigApplier(self)
        #: Settings changed that only a fresh process will pick up, and whether
        #: anything has been changed but not yet written to the config file.
        self._restart_needed: set[str] = set()
        self._config_dirty = False
        #: The playlist order the config *file* says, as opposed to the one in
        #: memory.  Kept so a remembered choice can tell whether the file has
        #: been edited since (see ``playlist.starting_order``).
        self._file_order = config.slideshow.order
        #: Set by the restart command; the CLI reads it after the loop ends.
        self.restart_requested = False
        #: Set by the shutdown command.  The CLI powers the Pi off once the
        #: loop has ended -- after the screen has been handed back, so the
        #: last thing on the wall is a picture rather than a half-torn-down
        #: frame.
        self.power_off_requested = False
        #: Set by the quit command.  The CLI turns it into a distinct exit
        #: status, because under systemd a clean exit is not a stop: with
        #: Restart=always, "quit" used to mean "black for five seconds".
        self.quit_requested = False
        self.paused = bool(config.slideshow.paused)
        #: What was left of the picture's time when the slideshow was paused,
        #: so resuming carries on where it stopped.  None means there is no
        #: countdown to carry on (started paused, or another picture went up
        #: while paused) and the picture gets a full interval.
        self._paused_remaining: float | None = None
        #: When a pause ends by itself.  Only a pause that was given a length
        #: has one -- a guest's (picframe3.control.guest); everybody else's
        #: lasts until somebody resumes.
        self._pause_until: float | None = None
        self.show_info = True
        self.display_on = True
        self._clock_minute: str | None = None
        self._info_until = 0.0
        self._dirty = True
        self._frames = 0
        self._last_frame_at = 0.0
        self._fps = 0.0
        self._fps_window = time.monotonic()
        self._scanning = False
        #: The USB stick (``library.usb_stick``, issue #4): where it is
        #: mounted, how to tell, whether it was in at the last look (None
        #: before the first), and whether it still waits for its scan.
        self.usb_mount = usb.MOUNT_POINT
        self._is_mounted = usb.stick_present
        self._usb_present: bool | None = None
        self._usb_pending = False
        self._usb_checked_at = 0.0
        #: Backups to a USB stick (issue #43).
        self.backups = backup.Backups(self)
        self._overlay_mtime: float | None = None
        #: The row the caption band starts at, while there is one, and the QR
        #: code that is up: what it says and where, or None.
        self._info_top: int | None = None
        self._qr_drawn: tuple | None = None
        self._qr_layout: tuple | None = None
        self._qr_check_at = 0.0
        #: What the codes open: no password on these, so they run out.
        self.save_links = phone.SaveLinks()
        self._location_pending: set[int] = set()
        #: The capture every waiting caller shares, so two open browser tabs
        #: asking for a screenshot at the same moment cost one read-back rather
        #: than one timing out into a 503.
        self._capture_request: asyncio.Future | None = None
        self._location_backfill_at = 0.0
        self._backfilling = False
        #: What the off-schedule last decided, or None when there is no
        #: schedule.  The schedule acts on its edges; between them the display
        #: belongs to whoever last touched it.
        self._scheduled_display: bool | None = None
        #: The motion sensor, as the watcher last saw it (see control/motion.py
        #: and _apply_motion).  Monotonic times, except the wall-clock copy of
        #: the last sighting, which is what the page and Home Assistant show.
        self._motion_detected = False
        self._motion_seen_at: float | None = None
        self._motion_seen_wall: float | None = None
        self._motion_error = ""
        self._display_on_since = time.monotonic()
        self._display_off_at: float | None = None
        #: When somebody last switched the screen by hand.  The sensor leaves
        #: the screen alone for ``motion.manual_minutes`` after that.
        self._manual_display_at: float | None = None
        #: The local date the rolling date filter was last resolved for.
        self._window_day = time.strftime("%Y-%m-%d")
        #: Library totals, cached.  state() is rebuilt on every event-stream
        #: push and every MQTT heartbeat, and these are COUNT(*) and SUM() over
        #: the whole index plus the folder and tag aggregates -- in the same
        #: loop that draws the screen.
        self._stats_cache: dict[str, Any] = {}
        self._stats_at = -1e9

    def _scan_exclusions(self) -> list[str]:
        """Folder names the scanner skips -- including the frame's own bin.

        picframe put the deleted folder inside the picture folders so it could
        be seen over the share, and that is still the sensible place for it.
        Left in the scan, every removed picture was noticed by inotify seconds
        later and indexed straight back in, which reads as "Remove does not
        work".
        """
        exclude = list(self.config.library.exclude)
        deleted = os.path.basename(
            os.path.expanduser(self.config.library.deleted_folder).rstrip("/"))
        if deleted and deleted not in exclude:
            exclude.append(deleted)
        # Syncthing keeps its marker and its trash can inside the folder it
        # syncs. Both are hidden, so `ignore_hidden` normally takes care of
        # them -- but somebody who turns that off to index a folder beginning
        # with a dot would otherwise find every photograph they have ever
        # removed back in the library, out of .stversions.
        # A backup on a stick holds the frame's own pictures a second time.
        for name in (".stfolder", ".stversions", usb.BACKUP_FOLDER):
            if name not in exclude:
                exclude.append(name)
        return exclude

    def _health_disk_path(self) -> str:
        """Which filesystem the free-space reading is about.

        The photographs', not the root filesystem: on a frame fed from a USB
        stick or a network share those are different disks, and the one that
        fills up is the one with the pictures on it.
        """
        configured = self.config.health.disk_path
        if configured:
            return os.path.expanduser(configured)
        folders = self.config.library.picture_folders
        return os.path.expanduser(folders[0]) if folders else ""

    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------
    def setup(self) -> None:
        cfg = self.config
        set_time_locale(cfg.viewer.locale)
        self.backend = create_backend(
            cfg.display.backend,
            device=cfg.display.device,
            connector=cfg.display.connector,
            vsync=cfg.display.vsync,
            mode=cfg.display.mode,
        )
        self.backend.make_current()
        self.renderer = Renderer(
            self.backend,
            background=tuple(cfg.display.background),
            transition=cfg.slideshow.transition,
            transition_time=cfg.slideshow.transition_time,
        )
        self.renderer.brightness = cfg.display.brightness
        self.renderer.rotate = cfg.display.rotate
        self.renderer.transition_pool = transitions.resolve_pool(
            cfg.slideshow.transition_choices)

        self.library = Library(cfg.library.database)
        self.removals = RemovalLog(cfg.library.deleted_folder)
        self.health.snapshot()   # kicks off the first reading on its own thread
        if cfg.sync.enabled:
            # Best effort, on a thread: if Syncthing is there this makes sure
            # it is still keeping the right folder, with the right direction,
            # and that its own page is still reachable. If it is not there,
            # this says so in the log and the settings page offers to install
            # it. Either way the frame starts.
            from . import sync as sync_module

            sync_module.apply_async(cfg)
        if cfg.geo.enabled:
            self.geocoder = Geocoder(
                os.path.expanduser(cfg.geo.cache),
                contact=cfg.geo.contact,
                enabled=cfg.geo.enabled,
                key_order=geocode_module.key_order_for(cfg.geo.detail, cfg.geo.key_order),
                suppress=cfg.geo.suppress,
                language=cfg.geo.language,
                shared_slot=screens.geocode_slot(),
            )
        self.scanner = Scanner(
            self.library,
            self.picture_roots(),
            follow_links=cfg.library.follow_links,
            geocoder=self.geocoder,
            include_videos=cfg.library.include_videos,
            ignore_hidden=cfg.library.ignore_hidden,
            exclude=self._scan_exclusions(),
            prune_max_fraction=cfg.library.prune_max_fraction,
            mounted_roots=[self.usb_mount] if cfg.library.usb_stick else [],
            is_mounted=self._is_mounted,
        )

        filters = Filters.from_dict(self.library.get_state("playlist_filters") or {})
        if cfg.library.subfolder:
            filters.subfolder = cfg.library.subfolder
        filters.include_videos = cfg.library.include_videos
        self.playlist = Playlist(
            self.library,
            # ``slideshow.shuffle`` is not consulted: it is a picframe leftover,
            # and a migrated ``shuffle: false`` quietly turned every restart
            # into an alphabetical slideshow.  ``order`` alone decides, and an
            # order picked on the running frame survives the restart.
            order=starting_order(self._file_order,
                                 self.library.get_state(ORDER_STATE_KEY)),
            filters=filters,
            recent_days=cfg.slideshow.recent_days,
            reshuffle_after=cfg.slideshow.reshuffle_after,
            portrait_pairs=self.pairs_fit(cfg.slideshow.portrait_pairs),
            pairs_same_folder=cfg.slideshow.portrait_pairs_same_folder,
        )
        self.playlist.use_ai_tags = bool(cfg.mcp.use_ai_tags)
        self._apply_usb_scope()
        # The last order somebody picked is the order in force, so the running
        # configuration says so too.  Without this the settings page and the
        # next Save showed the file's older value while the frame played the
        # remembered one -- which looks exactly like the choice being lost.
        cfg.slideshow.order = self.playlist.order
        self.loader = SlideLoader(
            self.screen_size, self._prepare_options()
        )
        _log.info("picframe3 %s ready on %s", __version__, self.backend.describe())
        # For the Update button's helper, which waits for exactly this before
        # it calls an update a success (and puts the old version back if it
        # never comes).
        if screens.screen_number():
            # One of two screens: the supervisor says it for both, once both
            # are up (screens.Supervisor._maybe_announce).
            mark_running(__version__, name=screens.ready_name(screens.screen_number()))
        else:
            mark_running(__version__)

    def _prepare_options(self) -> PrepareOptions:
        v = self.config.viewer
        return PrepareOptions(
            fit=v.fit,
            fit_choices=tuple(v.fit_choices or ("mat",)),
            fit_close=v.fit_close,
            background=tuple(int(c * 255) for c in self.config.display.background[:3]),
            blur_amount=v.blur_amount,
            blur_zoom=v.blur_zoom,
            blur_dim=v.blur_dim,
            upscale_limit=v.upscale_limit,
            max_decode_pixels=int(max(0.0, v.max_decode_megapixels) * 1_000_000),
            shrink_oversized=v.shrink_oversized,
            mat_style=MatStyle(
                style=v.mat_style,
                outer_color=tuple(v.mat_outer_color) if v.mat_outer_color else None,
                inner_color=tuple(v.mat_inner_color) if v.mat_inner_color else None,
                outer_border=v.mat_outer_border,
                inner_border=v.mat_inner_border,
                texture=v.mat_texture,
                inner_texture=v.mat_inner_texture,
                auto_inner_color=v.mat_auto_inner_color,
                bevel_width=v.mat_bevel_width,
                light=v.mat_light,
                tolerance=v.mat_tolerance,
                spread_pairs=bool(v.mat_spread_pairs),
            ),
            portrait_pairs=self.pairs_fit(self.config.slideshow.portrait_pairs),
            mat_videos=bool(v.mat_videos),
            kenburns_headroom=(
                self.config.slideshow.kenburns_zoom
                if self.config.slideshow.kenburns else 1.0
            ),
            kenburns_pan=(self.config.slideshow.kenburns
                          and self.config.slideshow.kenburns_style == "pan"),
        )

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------
    async def run(self) -> int:
        self.setup()
        tasks = [
            asyncio.create_task(self._command_loop(), name="commands"),
            asyncio.create_task(self._maintenance_loop(), name="maintenance"),
        ]
        tasks.extend(await self._start_services())
        try:
            await self._render_loop()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.shutdown()
        return 0

    async def _start_services(self) -> list[asyncio.Task]:
        tasks: list[asyncio.Task] = []
        cfg = self.config
        if cfg.http.enabled:
            try:
                from .control.http import HttpServer

                server = HttpServer(self, cfg.http)
                tasks.append(asyncio.create_task(server.run(), name="http"))
            except Exception as exc:
                _log.error("web interface disabled: %s", exc)
        if cfg.mqtt.enabled:
            try:
                from .control.mqtt import MqttBridge

                bridge = MqttBridge(self, cfg.mqtt)
                tasks.append(asyncio.create_task(bridge.run(), name="mqtt"))
            except Exception as exc:
                _log.error("MQTT disabled: %s", exc)
        if cfg.input.keyboard or cfg.input.touch or cfg.input.mouse:
            try:
                from .control.inputs import InputWatcher

                watcher = InputWatcher(self, cfg.input)
                tasks.append(asyncio.create_task(watcher.run(), name="input"))
            except Exception as exc:
                _log.info("input devices unavailable: %s", exc)
        # Always started, even when the watcher is off: it checks nothing
        # while disabled, and switching it on in the settings then takes effect
        # at the next check rather than at the next restart.
        tasks.append(asyncio.create_task(self.network.run(), name="network"))
        # Likewise the mailbox: nothing happens while `mail.enabled` is off.
        tasks.append(asyncio.create_task(self.mail.run(), name="mail"))
        # The same for the motion sensor: it claims the pin the moment
        # `motion.enabled` is ticked, and lets it go when it is unticked.
        from .control.motion import MotionWatcher

        tasks.append(asyncio.create_task(MotionWatcher(self).run(), name="motion"))
        if cfg.input.gpio_buttons:
            try:
                from .control.gpio import GpioButtons

                buttons = GpioButtons(self, cfg.input)
                tasks.append(asyncio.create_task(buttons.run(), name="gpio"))
            except Exception as exc:
                _log.info("GPIO buttons unavailable: %s", exc)
        return tasks

    async def _render_loop(self) -> None:
        """Draw, and keep drawing.

        Every pass is wrapped, because this task *is* the frame: an exception
        here used to end it, which ended `run()`, which ended the process --
        five seconds of black and a fresh start under systemd, and a permanently
        dark screen without it.  A malformed clock position or a driver hiccup
        is worth a log line and a skipped frame, not the appliance.

        Repeated failures are counted rather than merely logged: a fault that
        recurs every frame would otherwise fill the journal at sixty lines a
        second, so the loop slows down while it is failing.
        """
        assert self.renderer is not None
        await self._advance(initial=True)
        failures = 0
        while not self._stop.is_set():
            try:
                now = time.monotonic()
                if self.display_on:
                    # With the panel off the film is paused (see set_display),
                    # so there is nothing to poll and no deadline to push: the
                    # slide that was up when the screen went dark is the slide
                    # that is there when it comes back.
                    self._tick_video()
                self._tick_overlays(now)

                if (not self.paused and self.display_on
                        and now >= self._next_change_at):
                    await self._advance()
                    now = time.monotonic()

                wanted = self._dirty or self._animating(now)
                # Drawing into a buffer nothing will present is pure heat.  The
                # exception is a screenshot: /api/screenshot asks for a frame
                # and is answered while the display is off, which is the whole
                # point of being able to look at the frame from elsewhere.
                if wanted and (self.display_on or self._capture_request is not None):
                    self.renderer.draw(after_draw=self._capture_hook())
                    self._dirty = False
                    self._frames += 1
                    self._last_frame_at = time.monotonic()
                failures = 0
            except asyncio.CancelledError:
                raise
            except Exception:
                failures += 1
                if failures <= 3 or failures % 100 == 0:
                    _log.exception("frame %d failed; carrying on", failures)
                await asyncio.sleep(min(5.0, 0.1 * failures))
                continue

            await asyncio.sleep(self._sleep_for(time.monotonic()))

    # ------------------------------------------------------------------
    # Screenshots
    # ------------------------------------------------------------------
    def _capture_hook(self):
        """A hook for the renderer, or None when nobody is waiting for a frame."""
        request = self._capture_request
        if request is None or request.done():
            return None

        def grab() -> None:
            try:
                capture = getattr(self.renderer, "capture", None) or self.backend.capture
                request.set_result(capture())
            except Exception as exc:  # pragma: no cover - driver dependent
                if not request.done():
                    request.set_exception(exc)

        return grab

    async def screenshot(self, timeout: float = 15.0) -> bytes:
        """Exactly what is on the screen right now, as a PNG.

        There is no desktop here and therefore no screenshot tool, so the frame
        provides its own: the next frame it draws is read back before it is
        presented.  That makes "it looks wrong on the frame" something you can
        attach to a message rather than describe.

        The timeout is generous because the render loop can be busy for a
        second or two preparing a slide, and a capture that fails while the
        frame is merely busy would be worse than useless.
        """
        loop = asyncio.get_running_loop()
        request = self._capture_request
        if request is None or request.done():
            # One slot meant two callers overwrote each other: the first waited
            # out its fifteen seconds for a frame nobody was going to hand it.
            # Everyone arriving before the next frame now shares one capture.
            request = loop.create_future()
            self._capture_request = request
        self._dirty = True                      # make sure a frame is drawn
        pixels = await asyncio.wait_for(asyncio.shield(request), timeout)
        if self._capture_request is request:
            # Otherwise a full-screen read-back (8 MB at 1080p) stays referenced
            # until the next screenshot, on a device with MemoryMax=75%.
            self._capture_request = None
        return await loop.run_in_executor(None, _encode_png, pixels)

    def _animating(self, now: float) -> bool:
        r = self.renderer
        if r is None:
            return False
        if r.in_transition:
            return True
        if self._video_playing() or self._video_pending():
            return True
        if (self.config.slideshow.kenburns and r.current is not None
                and r.current.kenburns
                and now - r.current.started < r.current.duration):
            return True
        # A caption fading in or out is the one thing that still moves on an
        # otherwise finished frame.  Without this the loop would idle at two
        # wake-ups a second and a 1.5 s fade would arrive in three visible
        # steps instead of a fade.
        if r.has_overlay("info") and self._info_fade(now)[1]:
            return True
        return False

    def _sleep_for(self, now: float) -> float:
        cfg = self.config.display
        if self._animating(now):
            # On KMS the page flip already blocked until the vblank, so all
            # that is left to wait is the rest of the frame budget.  Sleeping a
            # whole frame *on top of* the flip would beat against the panel's
            # refresh -- 50 ms one frame, 67 ms the next -- and that uneven
            # cadence is exactly what an even fade shows up.
            period = 1.0 / max(cfg.fps_limit, 1.0)
            return max(0.0, period - (now - self._last_frame_at))
        # Nothing is moving.  On KMS the last flipped frame stays on screen, so
        # the loop can idle almost completely -- it only has to wake often
        # enough to notice a command or the next slide becoming due.
        if not self.display_on:
            # And with the screen off nothing becomes due at all: the slideshow
            # is on hold, so the loop only has to stay responsive to commands.
            return 0.5
        until_change = max(0.0, self._next_change_at - now)
        return min(0.5, max(0.05, until_change))

    # ------------------------------------------------------------------
    # Slides
    #
    # The slideshow itself lives in picframe3.slideshow: one implementation of
    # "show this picture", one lock around it, one place where the timing is
    # decided.  What is left here is the frame's half of that conversation --
    # the things a slide change has to do to the *rest* of the appliance -- and
    # a set of thin delegations, so that "the next picture" is still spelled
    # the same way from the command handler, the API and the tests.
    # ------------------------------------------------------------------
    async def _advance(self, *, initial: bool = False, backwards: bool = False) -> None:
        await self.slideshow.advance(initial=initial, backwards=backwards)

    async def _jump(self, payload: dict) -> None:
        await self.slideshow.jump(payload)

    def mark_dirty(self) -> None:
        """Draw another frame: something on screen has changed."""
        self._dirty = True

    def describe_empty(self) -> tuple[str, str]:
        """What to write on the screen when there is nothing to show.

        A filter that matches nothing is the one way a working frame goes
        blank, and "No pictures yet" would send its owner looking at the
        folder, the scan and the SD card.  Say which it is.
        """
        filtered = (self.playlist is not None and self.playlist.filters.active
                    and (self.library.stats().get("files", 0) if self.library else 0))
        message = "Nothing matches the filter" if filtered else "No pictures yet"
        subtitle = (self.playlist.filters.describe() if filtered
                    else "Looking in " + ", ".join(self.picture_roots()))
        return message, subtitle

    @property
    def screen_size(self) -> tuple[int, int]:
        """The picture's size as the viewer sees it.

        Portrait on a monitor hung upright (``display.rotate`` 90 or 270),
        although the panel reports itself as landscape: photographs, captions
        and the clock are all laid out for what is on the wall.
        """
        size = getattr(self.renderer, "size", None)
        if isinstance(size, tuple):
            return size
        return self.backend.width, self.backend.height

    def pairs_fit(self, wanted: bool) -> bool:
        """Two upright photos side by side only make sense on a wide screen."""
        width, height = self.screen_size
        return bool(wanted) and width > height

    def on_slide_shown(self, group: list[Record]) -> None:
        """Everything outside the slideshow that a new picture has to touch."""
        if self.paused:
            # Stepped to another picture while paused: the countdown that was
            # saved belonged to the one before, so this one starts afresh.
            self._paused_remaining = None
        self._build_info_overlay(group)
        self._info_until = self._slide_started + self.config.viewer.text_seconds
        self._request_location(group)
        self._publish()

    # -- delegations -------------------------------------------------------
    @property
    def current(self) -> list[Record]:
        return self.slideshow.current

    @current.setter
    def current(self, value: list[Record]) -> None:
        self.slideshow.current = value

    @property
    def _current_fit(self) -> str:
        return self.slideshow.current_fit

    @property
    def _next_change_at(self) -> float:
        return self.slideshow.next_change_at

    @_next_change_at.setter
    def _next_change_at(self, value: float) -> None:
        self.slideshow.next_change_at = value

    @property
    def _slide_started(self) -> float:
        return self.slideshow.slide_started

    @_slide_started.setter
    def _slide_started(self, value: float) -> None:
        self.slideshow.slide_started = value

    @property
    def _video_started(self) -> bool:
        return self.slideshow.video_started

    @_video_started.setter
    def _video_started(self, value: bool) -> None:
        self.slideshow.video_started = value

    @property
    def _placeholder_shown(self):
        return self.slideshow.placeholder_shown

    def _slide_duration(self, group: list[Record]) -> float:
        return self.slideshow.slide_duration(group)

    def _video_window(self) -> float:
        return self.slideshow.video_window()

    def _video_playing(self) -> bool:
        return self.slideshow.video_playing()

    def _video_pending(self) -> bool:
        return self.slideshow.video_pending()

    def _tick_video(self) -> None:
        self.slideshow.tick_video()

    def _start_video(self, path: str | None) -> None:
        self.slideshow.start_video(path)

    def _stop_video(self) -> None:
        self.slideshow.stop_video()

    def _next_change_in(self, now: float) -> float:
        return self.slideshow.next_change_in(now)

    def _library_stats(self) -> dict[str, Any]:
        """Library totals, refreshed at most every few seconds.

        ``state()`` is rebuilt on every push to the event stream and every MQTT
        heartbeat -- several times a second during a transition -- and these are
        ``COUNT(*)`` and ``SUM()`` over the whole index plus the folder and tag
        aggregates, run in the thread that draws the picture.  A watching
        browser made the cross-fade stutter.  A few seconds stale is invisible;
        a stuttering fade is not.
        """
        if self.library is None:
            return {}
        now = time.monotonic()
        if now - self._stats_at > 5.0:
            self._stats_at = now
            self._stats_cache = self.library.stats()
            self._removed_cache = self.removals.summary() if self.removals else {}
            # Held-out pictures ride along in the same five-second cache: the
            # number a watcher cares about is "how many removed pictures are
            # back on the disk", and it belongs next to the removal counts.
            self._removed_cache.update(self.library.hold_summary())
        return self._stats_cache

    def _removed_summary(self) -> dict[str, Any]:
        self._library_stats()               # refreshes both together
        return getattr(self, "_removed_cache", {})

    def invalidate_stats(self) -> None:
        """Force the next state() to re-count, after something changed them."""
        self._stats_at = -1e9

    def _video_payload(self) -> dict[str, Any]:
        return self.slideshow.video_payload()

    # ------------------------------------------------------------------
    # Place names
    # ------------------------------------------------------------------
    def _request_location(self, group: list[Record]) -> None:
        """Resolve the place name for a picture that has coordinates but no name.

        picframe did this at display time, and that turns out to be the right
        moment: it means switching geocoding on later fills the library in as
        you watch it, rather than requiring a full re-index that a scan would
        skip anyway because none of the files changed.
        """
        if self.geocoder is None or self.scanner is None:
            return
        record = group[0]
        if record.location or record.latitude is None or record.longitude is None:
            return
        if record.id in self._location_pending:
            return
        self._location_pending.add(record.id)
        asyncio.create_task(self._resolve_location(record))

    async def _resolve_location(self, record: Record) -> None:
        try:
            loop = asyncio.get_running_loop()
            location = await loop.run_in_executor(
                None, self.scanner.resolve_location, record.latitude, record.longitude
            )
            if not location:
                return
            self.library.set_location(record.id, location)
            record.location = location
            if self.current and self.current[0].id == record.id:
                self._build_info_overlay(self.current)
                self._dirty = True
                self._publish()
        except Exception as exc:  # pragma: no cover - network
            _log.debug("could not resolve a place name: %s", exc)
        finally:
            self._location_pending.discard(record.id)

    async def _restyle_locations(self) -> None:
        """Rewrite every place name after the wording settings change.

        The geocache holds Nominatim's raw replies, so this is a pass over the
        index and the cache with no network at all -- which is the whole point
        of caching the reply rather than the formatted string.

        It runs in a worker thread.  Done inline it walked thousands of rows
        with a query each, in the same loop that draws the screen: the picture
        froze mid-transition, the web interface stopped answering and MQTT ran
        into its keep-alive, for anything from seconds to a minute -- and it did
        it for every geo setting, including the ones that cannot change a single
        name.
        """
        if self.geocoder is None or self.library is None:
            return
        cfg = self.config.geo
        self.geocoder.set_style(
            geocode_module.key_order_for(cfg.detail, cfg.key_order), cfg.suppress)
        loop = asyncio.get_running_loop()
        changed = await loop.run_in_executor(None, self._rewrite_locations)
        _log.info("place names rewritten as %r (%d changed)", cfg.detail, changed)
        if self.current:
            for record in self.current:
                fresh = self.library.get(record.id)
                if fresh is not None:
                    record.location = fresh.location
            self._build_info_overlay(self.current)
            self._dirty = True

    def _rewrite_locations(self) -> int:
        changed = 0
        for file_id, lat, lon in self.library.with_position():
            name = self.geocoder.lookup(lat, lon, cached_only=True)
            record = self.library.get(file_id)
            if record is not None and (record.location or "") != (name or ""):
                self.library.set_location(file_id, name)
                changed += 1
        return changed

    # ------------------------------------------------------------------
    # Overlays
    # ------------------------------------------------------------------
    def _text_style(self, size: int, justify: str = "L", opacity: float = 1.0) -> TextStyle:
        v = self.config.viewer
        return TextStyle(
            font_path=v.font, size=size, justify=justify, opacity=opacity,
            margin_x=v.text_margin_x, margin_y=v.text_margin_y,
        )

    def _build_info_overlay(self, group: list[Record]) -> None:
        assert self.renderer is not None
        self._info_top = None
        if not self.show_info or not self.config.viewer.show_text:
            self.renderer.set_overlay("info", None)
            return
        columns = [
            overlay_builders.format_info_lines(
                record.as_meta(),
                self.config.viewer.show_text,
                date_format=self.config.viewer.date_format,
                location=record.location,
                paused=self.paused and index == 0,
            )
            for index, record in enumerate(group[:2])
        ]
        lines = columns if len(columns) > 1 else columns[0]
        placement = overlay_builders.info_bar(
            lines,
            self.screen_size,
            self._text_style(self.config.viewer.text_size,
                             self.config.viewer.text_justify,
                             self.config.viewer.text_opacity),
            scrim_opacity=self.config.viewer.text_scrim,
            separator=self.config.viewer.text_separator,
            background=self.config.viewer.text_background,
            pictures=self.slideshow.current_columns,
        )
        if placement is None:
            self.renderer.set_overlay("info", None)
            return
        self.renderer.set_overlay("info", placement.image, x=placement.x, y=placement.y,
                                  alpha=0.0, z=10)
        self._info_top = placement.y

    def _peek_seconds(self, payload: dict[str, Any] | None = None) -> float:
        """How long a caption asked for by hand stays up.

        ``{"seconds": 90}`` in the command wins, then ``viewer.peek_seconds``,
        then the automatic caption time -- so a frame that has never heard of
        peeking behaves exactly as it did.  A deliberate reveal is a different
        act from the caption that comes with each picture, and wanting to read
        it for a minute should not mean every slide's caption lasting a minute.
        """
        asked = (payload or {}).get("seconds")
        if asked is not None:
            try:
                value = float(asked)
            except (TypeError, ValueError):
                value = 0.0
            if value > 0:
                return value
        return (self.config.viewer.peek_seconds
                or self.config.viewer.text_seconds)

    @staticmethod
    def _ease(t: float) -> float:
        """Smoothstep: flat at both ends, steepest in the middle.

        A straight ramp starts and stops abruptly, which reads as a snap even
        at 30 fps; easing the two ends is what makes the caption look like it
        is arriving rather than being switched on.
        """
        t = max(0.0, min(1.0, t))
        return t * t * (3.0 - 2.0 * t)

    def _info_fade(self, now: float) -> tuple[float, bool]:
        """Caption opacity right now, and whether it is still on the move.

        The second value drives the render loop: while it is true the loop has
        to keep drawing, because nothing else on the frame is changing.
        """
        start = self._slide_started + self.config.slideshow.transition_time
        end = self._info_until
        # A quarter of however long this caption is up for, so a 40-second
        # reveal fades like a 16-second one rather than snapping on -- and so
        # that `text_seconds: 0` (captions only when asked for) does not make
        # every reveal instant.
        fade = max(0.001, min(1.5, (end - start) / 4))
        if self.paused:
            return 1.0, False
        if now < start:
            # Wake up shortly before the fade is due, so its first step is not
            # whatever the idle sleep happens to land on.
            return 0.0, (start - now) <= 1.0
        if now < start + fade:
            return self._ease((now - start) / fade), True
        if now < end - fade:
            return 1.0, False
        if now < end:
            return self._ease((end - now) / fade), True
        return 0.0, False

    def _tick_overlays(self, now: float) -> None:
        renderer = self.renderer
        if renderer is None:
            return
        # Info text: fade in after the transition, hold, fade out.
        if renderer.has_overlay("info"):
            alpha = self._info_fade(now)[0]
            current = renderer.overlays["info"].alpha
            if abs(current - alpha) > 0.001:
                renderer.overlay_alpha("info", alpha)
                self._dirty = True

        # Clock: rebuilt only when the displayed string changes.
        if self.config.viewer.show_clock:
            extra = self._clock_extra()
            stamp = time.strftime(self.config.viewer.clock_format) + "\x00" + extra
            if stamp != self._clock_minute:
                self._clock_minute = stamp
                placement = overlay_builders.clock(
                    self.screen_size,
                    self._text_style(self.config.viewer.clock_size,
                                     self.config.viewer.clock_position[1],
                                     self.config.viewer.clock_opacity),
                    fmt=self.config.viewer.clock_format,
                    extra=extra,
                    position=self.config.viewer.clock_position,
                    offset_pct=tuple(self.config.viewer.clock_offset_pct),
                    background=self.config.viewer.clock_background,
                    background_opacity=self.config.viewer.text_scrim,
                )
                if placement is not None:
                    renderer.set_overlay("clock", placement.image, x=placement.x,
                                         y=placement.y, alpha=1.0, z=20)
                    self._dirty = True
        elif renderer.has_overlay("clock"):
            renderer.set_overlay("clock", None)
            self._clock_minute = None
            self._dirty = True

        self._tick_user_overlay()
        self._tick_pause_qr(now)

    def _clock_extra(self) -> str:
        """A second line under the time, taken from a file anything can write."""
        path = self.config.viewer.clock_extra_file
        if not path:
            return ""
        for candidate in (path, "/dev/shm/clock.txt"):   # picframe's old path
            try:
                with open(candidate, encoding="utf-8") as fh:
                    return fh.read(240).strip()
            except OSError:
                continue
        return ""

    def _tick_pause_qr(self, now: float) -> None:
        """The QR code that hands the picture to a phone, while paused."""
        viewer = self.config.viewer
        paths = tuple(r.path for r in self.current[:2] if r.id is not None)
        if not (viewer.pause_qr and self.paused and paths):
            self._show_pause_qr(None)
            self._qr_layout = None
            return
        at_top = (viewer.show_clock and overlay_builders.normalise_position(
            viewer.clock_position) == "BR")
        layout = (paths, self.screen_size, self._info_top, at_top)
        if layout == self._qr_layout and now < self._qr_check_at:
            return
        # Asked again every few seconds even when nothing has moved: a frame
        # paused for an evening can lose its Wi-Fi or be given a new address,
        # and the code on the screen would then lead nowhere.  Asking for the
        # word again is also what keeps the link alive while it is up.
        self._qr_layout = layout
        self._qr_check_at = now + 5.0
        url = phone.page_url(self.config.http, self.save_links.word(paths))
        self._show_pause_qr((url, *layout[1:]) if url else None)

    def _show_pause_qr(self, wanted: tuple | None) -> None:
        if wanted == self._qr_drawn:
            return
        self._qr_drawn = wanted
        self._dirty = True
        if wanted is None:
            self.renderer.set_overlay("pause_qr", None)
            return
        url, size, floor, at_top = wanted
        try:
            placement = overlay_builders.qr_code(url, size, floor=floor, top=at_top)
        except ImportError:
            self.renderer.set_overlay("pause_qr", None)
            _log.warning("the QR code while paused needs segno (%s)",
                         install_hint("web"))
            return
        self.renderer.set_overlay("pause_qr", placement.image, x=placement.x,
                                  y=placement.y, alpha=1.0, z=30)

    def _tick_user_overlay(self) -> None:
        """Watch a PNG on disk so other software can draw on the frame."""
        path = self.config.viewer.overlay_image
        renderer = self.renderer
        if renderer is None or not path:
            return
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            if self._overlay_mtime is not None:
                renderer.set_overlay("user", None)
                self._overlay_mtime = None
                self._dirty = True
            return
        if mtime == self._overlay_mtime:
            return
        self._overlay_mtime = mtime
        try:
            from PIL import Image

            with Image.open(path) as img:
                image = img.convert("RGBA").resize(
                    self.screen_size, Image.LANCZOS
                )
            renderer.set_overlay("user", image, x=0, y=0, alpha=1.0, z=5)
            self._dirty = True
        except Exception as exc:
            _log.debug("cannot load overlay image %s: %s", path, exc)

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------
    async def _command_loop(self) -> None:
        while not self._stop.is_set():
            command = await self.bus.get(timeout=0.5)
            if command is None:
                continue
            try:
                await self.handle(command)
            except Exception:
                _log.exception("command %s failed", command.action)

    async def handle(self, command: Command) -> None:
        action = command.action
        payload = command.payload
        _log.debug("command %s %s (from %s)", action.value, payload, command.source)

        if action is Action.NEXT:
            await self._advance()
        elif action is Action.PREVIOUS:
            await self._advance(backwards=True)
        elif action in (Action.PAUSE, Action.RESUME, Action.TOGGLE_PAUSE):
            was_paused = self.paused
            self.paused = (
                True if action is Action.PAUSE
                else False if action is Action.RESUME
                else not self.paused
            )
            if self.video is not None:
                self.video.pause(self.paused)
            now = time.monotonic()
            self._pause_until = self._pause_end(payload, was_paused, now)
            if self.paused and not was_paused:
                self._paused_remaining = max(0.0, self._next_change_at - now)
            elif was_paused and not self.paused:
                # Resuming carries on where the pause stopped, the way a paused
                # song or film does.  It used to start a full interval again,
                # so a pause added time instead of holding it (reader report,
                # Nov 2026).  A few seconds at least, so a picture paused just
                # before its change does not vanish the moment P is pressed.
                remaining = self._paused_remaining
                self._paused_remaining = None
                if remaining is None:
                    remaining = float(self.config.slideshow.interval)
                self._next_change_at = now + max(RESUME_MIN_SECONDS, remaining)
            if self.current:
                self._build_info_overlay(self.current)
            self._dirty = True
        elif action is Action.JUMP:
            await self._jump(payload)
        elif action is Action.DELETE:
            await self._delete_current(source=command.source)
        elif action is Action.RESTORE:
            await self._restore_removed(command.payload.get("stored_as", ""))
        elif action is Action.RELEASE:
            await self._release_removed(command.payload.get("stored_as", ""),
                                        source=command.source)
        elif action in (Action.DISPLAY_ON, Action.DISPLAY_OFF, Action.DISPLAY_TOGGLE):
            want = (
                True if action is Action.DISPLAY_ON
                else False if action is Action.DISPLAY_OFF
                else not self.display_on
            )
            # Whoever sent this -- the page, Home Assistant, a key, a button --
            # is a person, and the motion sensor leaves their choice alone
            # for a while (see _apply_motion).
            self._manual_display_at = time.monotonic()
            self.set_display(want)
        elif action is Action.BRIGHTNESS:
            value = float(payload.get("value", 1.0))
            self.set_brightness(value)
        elif action in (Action.INFO_TOGGLE, Action.INFO_SHOW, Action.INFO_HIDE):
            if action is Action.INFO_HIDE:
                self.show_info = False
            elif action is Action.INFO_TOGGLE:
                self.show_info = not self.show_info
            else:
                self.show_info = True
            if self.current:
                self._build_info_overlay(self.current)
            if self.show_info and self.current:
                # Fade it in from wherever it is, rather than snapping it on:
                # the fade is measured from the slide's start, so start the
                # caption's clock now.  (This line used to be a no-op --
                # _slide_started is never in the future.)
                self._slide_started = (time.monotonic()
                                       - self.config.slideshow.transition_time)
                self._info_until = time.monotonic() + self._peek_seconds(payload)
            self._dirty = True
        elif action is Action.CLOCK_TOGGLE:
            self.config.viewer.show_clock = not self.config.viewer.show_clock
            self._clock_minute = None
            self._config_dirty = True        # it is a setting, and it is unsaved
            self._dirty = True
        elif action is Action.SET_CONFIG:
            self._apply_setting(payload.get("key", ""), payload.get("value"))
        elif action is Action.SET_FILTERS:
            self.set_filters(payload)
            await self._advance()
        elif action is Action.RESCAN:
            asyncio.create_task(self._rescan())
        elif action is Action.RELOAD:
            self._reload_config()
        elif action is Action.RESTART:
            self.request_restart()
        elif action is Action.SHUTDOWN:
            self.request_power_off()
        elif action is Action.QUIT:
            # Under systemd a clean exit is not a stop -- Restart=always brings
            # the frame straight back -- so say plainly that this was a quit and
            # let the CLI exit with the status the unit file knows about.
            self.quit_requested = True
            self._stop.set()
        self._publish()

    def _pause_end(self, payload: dict, was_paused: bool, now: float) -> float | None:
        """When the pause that has just been asked for ends, or ``None``.

        ``{"seconds": 600}`` gives it a length.  Asking again starts that
        length afresh, and a plain pause on top of it makes it a pause without
        an end.  The other way round it is left alone: a guest who presses
        Pause on a frame its owner has paused does not get to restart it.
        """
        if not self.paused:
            return None
        try:
            seconds = float(payload.get("seconds") or 0)
        except (TypeError, ValueError):
            seconds = 0.0
        if not 0 < seconds < float("inf"):
            return None
        if was_paused and self._pause_until is None:
            return None
        return now + seconds

    @property
    def pause_left(self) -> float | None:
        """Seconds until the pause ends by itself; ``None`` if it does not."""
        if self._pause_until is None:
            return None
        return max(0.0, self._pause_until - time.monotonic())

    def _end_timed_pause(self, now: float) -> None:
        if self._pause_until is not None and now >= self._pause_until:
            self._pause_until = None
            _log.info("the pause is over; carrying on")
            self.bus.submit(Command(Action.RESUME, source="timer"))

    # ------------------------------------------------------------------
    # Which pictures are in the running
    # ------------------------------------------------------------------
    def set_filters(self, patch: dict[str, Any]) -> None:
        """Apply a filter patch from any surface, and keep the rest in step.

        The payload is a patch, not a replacement: Home Assistant sends one
        text box at a time.  ``{"reset": true}`` clears the lot.

        The folder is the one filter that is also a setting
        (``library.subfolder``), because it is the one people want to survive
        a restart.  Writing it back here is what stops the settings page and
        the filter panel from showing two different answers.
        """
        if self.playlist is None:
            return
        new = self.playlist.filters.merged(patch)
        self.playlist.set_filters(new)
        if new.subfolder != self.config.library.subfolder:
            self.config.library.subfolder = new.subfolder
            self._config_dirty = True
        _log.info("filter: %s (%d pictures)", new.describe(), self.playlist.size)

    def folder_choices(self) -> list[str]:
        """The folders a dropdown may offer, relative to the picture roots.

        Relative, because ``/home/pi/Pictures/2024/Italy`` is unreadable in a
        Home Assistant select and matches the same pictures as ``2024/Italy``
        -- the filter looks for those whole folder names anywhere in the path
        (``Library.folder_clause``).

        The folders above them are offered too, although they hold no picture
        of their own: ``South_Africa/South_Africa_2004`` shows the whole trip
        when the pictures are in a folder per day inside it (3.22.0).
        """
        if self.library is None:
            return []
        roots = [os.path.expanduser(p).rstrip("/") for p in self.picture_roots()]
        out: list[str] = []
        for path, _count in self.library.folders():
            names = [path]          # outside every picture folder: as it is
            for root in roots:
                if path == root:
                    names = []
                    break
                if path.startswith(root + "/"):
                    parts = path[len(root) + 1:].split("/")
                    names = ["/".join(parts[:depth]) for depth in range(1, len(parts) + 1)]
                    break
            for name in names:
                if name not in out:
                    out.append(name)
        return sorted(out)

    def _filters_payload(self) -> dict[str, Any]:
        if self.playlist is None:
            return {}
        payload = self.playlist.filters.as_dict()
        # A Home Assistant select warns on every state it has no option for,
        # so it is told plainly when the folder was set from somewhere else.
        subfolder = payload.get("subfolder") or ""
        payload["folder_choice"] = (
            subfolder if not subfolder or subfolder in self._folder_options
            else ANY_OTHER
        )
        payload["matching"] = self.playlist.size
        return payload

    @property
    def _folder_options(self) -> list[str]:
        """Cached: the state document is rebuilt several times a second, and
        walking the folder table each time to answer one dropdown would be a
        database query per frame."""
        now = time.monotonic()
        if now - getattr(self, "_folder_cache_at", -1e9) > 30.0:
            self._folder_cache_at = now
            self._folder_cache = self.folder_choices()
        return getattr(self, "_folder_cache", [])

    def _apply_setting(self, key: str, value: Any) -> None:
        """Write one setting and make the running frame match it.

        Every surface ends up here -- the settings page, MQTT, `picframe3
        config --set` -- so this is the one place that has to be careful: a
        value arriving from the network must not be able to point the frame at
        a file outside the places it is allowed to write, and a secret must not
        be written into the log on its way past.
        """
        if not key:
            return
        if key in uischema.SECRETS and value == uischema.REDACTED:
            return          # a masked secret read back and written unchanged
        problem = (uischema.check_path_setting(key, value, self.config)
                   or screens.refusal(key))
        if problem:
            # The last line of defence, whichever surface the value came from.
            _log.warning("refusing %s: %s", key, problem)
            return
        try:
            applied = self.config.set(key, value)
        except (KeyError, ValueError, TypeError) as exc:
            _log.warning("cannot set %s: %s", key, exc)
            return
        # Never the value itself for a secret: setting the broker password from
        # the settings page used to write it into the journal and the log file,
        # on a device whose logs nobody ever rotates.
        shown = uischema.REDACTED if key in uischema.SECRETS else repr(applied)
        _log.info("config %s = %s", key, shown)
        self._config_dirty = True
        if uischema.needs_restart(key):
            self._restart_needed.add(key)
        self.applier.apply(key)

    def _reload_config(self) -> None:
        """Re-read the config file and apply everything that changed.

        This used to apply five settings out of sixty and then clear both
        status flags, so the frame reported itself up to date while running the
        old brightness, rotation, log level, playlist order and filters.  It
        goes through the same table as every other change now, and the
        "restart required" list is rebuilt from what actually changed rather
        than emptied.
        """
        if not self.config.source_path:
            return
        try:
            fresh = Config.from_file(self.config.source_path)
        except Exception as exc:
            _log.error("cannot reload config: %s", exc)
            return
        if screens.screen_number() == 2:
            main_path = os.environ.get(screens.MAIN_CONFIG_ENV, "")
            try:
                screens.enforce(fresh, Config.load(main_path or None))
            except Exception:
                screens.enforce(fresh, Config())
        before = self.config.as_dict()
        file_order = fresh.slideshow.order
        if self.playlist and file_order == self._file_order:
            # The file's order has not been touched since it was last read or
            # written, so a reload is no reason to throw away the order last
            # picked on the web page or in Home Assistant.
            fresh.slideshow.order = self.playlist.order
        self.config = fresh
        self._file_order = file_order
        changed = settings_module.changed_keys(before, fresh.as_dict())
        self._restart_needed = settings_module.restart_required(changed)
        self.applier.apply_all(changed)
        # After applying, not before: applying the brightness goes through
        # set_brightness(), which quite rightly marks the configuration dirty.
        # Clearing first left every reload reporting unsaved changes for ever.
        self._config_dirty = False
        self._clock_minute = None
        self._dirty = True
        _log.info("configuration reloaded (%d settings changed)", len(changed))

    async def _move_to_trash(self, record: Any, *, source: str = "",
                             hold: bool = True, duplicate_of: str = "",
                             ) -> dict[str, Any] | None:
        """Move one picture into the deleted folder and write it down.

        The one place a picture leaves the library: the Remove button, the
        keyboard and Home Assistant come through :meth:`_delete_current`, the
        duplicate check through :meth:`_remove_duplicates`.  ``hold`` keeps the
        picture's content out of the playlist for good, which is what a removal
        means -- and exactly what a duplicate's removal must not do, because the
        copy that stays has the same content.  ``None`` if the file could not be
        moved.
        """
        target_dir = os.path.expanduser(self.config.library.deleted_folder)
        os.makedirs(target_dir, exist_ok=True)
        destination = free_path(target_dir, os.path.basename(record.path))
        try:
            # Off the event loop.  The deleted folder is often on another
            # filesystem -- a stick, a share -- and then this is a full copy:
            # done inline, a two-gigabyte video froze the picture, the web
            # interface and MQTT for minutes.
            await asyncio.get_running_loop().run_in_executor(
                None, shutil.move, record.path, destination)
        except OSError as exc:
            _log.error("cannot move %s aside: %s", record.path, exc)
            return None
        _log.info("moved %s to %s", record.path, destination)
        # What the picture *is*, taken at its new home -- same bytes, and the
        # old path is already gone.  This is what makes the removal stick: a
        # deleted row is undone by any copy of the file landing back in the
        # folder, and with a two-way sync, a restored backup or a USB stick
        # that is not a hypothetical.  Off the event loop, because it reads the
        # whole file and the deleted folder is often a share.
        digest = await asyncio.get_running_loop().run_in_executor(
            None, file_digest, destination)
        # Before forget(), never after: the database row is the only place the
        # title, the date taken, the place name and the tags exist, and
        # forget() deletes it.  Journal first and a removal stays explicable
        # even if the picture is never restored.
        self.removals.record(record, os.path.basename(destination), source=source,
                             digest=digest or "", duplicate_of=duplicate_of)
        if digest and hold:
            self.library.hold(digest, size=record.size, path=record.path,
                              stored_as=os.path.basename(destination))
        elif not digest:
            # Unreadable at the new path: the removal still works, it just
            # cannot be recognised if the picture comes back.  Say so rather
            # than quietly promising something weaker than usual.
            _log.warning("could not read %s back to remember it; this removal is "
                         "remembered by path only", destination)
        self.library.forget([record.path])
        return {"destination": destination, "digest": digest or ""}

    async def _delete_current(self, source: str = "") -> None:
        if not self.current:
            return
        record = self.current[0]
        if not self.config.http.allow_delete and source in ("http", "mqtt"):
            # The switch the settings page offers, and the one the reference
            # documented, finally does something.  A key press or a GPIO button
            # is somebody standing at the frame and is never refused.
            _log.warning("refusing to remove %s: removal from the network is off",
                         self.current[0].path)
            return
        moved = await self._move_to_trash(record, source=source, hold=True)
        if moved is None:
            return
        digest = moved["digest"]
        if digest:
            # A second copy of the same photograph elsewhere in the library
            # comes off the wall now rather than at the next scan.  Only files
            # of exactly this size are read, which is nearly always none --
            # and after forget(), so the row of the picture that has just been
            # moved away is not one of them.
            await asyncio.get_running_loop().run_in_executor(
                None, self._hold_existing_copies, digest, record.size)
        self.playlist.refresh()
        self.invalidate_stats()
        await self._advance()

    # -- duplicates --------------------------------------------------------
    def duplicate_finder(self):
        """The duplicate check, made on first use.  Rebuilt if the library changed."""
        from .library.duplicates import DuplicateFinder

        finder = getattr(self, "_duplicate_finder", None)
        if finder is None or finder.library is not self.library:
            finder = self._duplicate_finder = DuplicateFinder(self.library)
        return finder

    async def _remove_duplicates(self, groups: list[dict[str, Any]] | None = None,
                                 source: str = "") -> dict[str, Any]:
        """Remove extra copies of identical files, keeping one of each.

        ``groups`` is ``[{"keep": id, "remove": [id, ...]}, ...]``; ``None``
        settles every group the last check found with its suggestion.

        The copies go the way every removal goes -- into the deleted folder,
        with a journal line, so the Removed tab can put one back or delete it
        for good.  Two differences, both on purpose: the removal is **not held
        out**, because the copy that stays has the same content and holding it
        would take the very picture that was meant to stay off the wall; and
        each copy is hashed again against the one that stays right before it
        moves, so a file that changed since the check is left alone.
        """
        if self.library is None or self.removals is None:
            return {"ok": False, "error": "no library"}
        if not self.config.http.allow_delete and source in ("http", "mqtt"):
            _log.warning("refusing to remove duplicates: removal from the network is off")
            return {"ok": False, "error": "removal from the network is off"}
        finder = self.duplicate_finder()
        if groups is None:
            groups = finder.suggestions()
        loop = asyncio.get_running_loop()
        removed_ids: set[int] = set()
        removed_paths: set[str] = set()
        skipped: list[dict[str, Any]] = []
        freed = 0
        for group in groups:
            try:
                keep_id = int(group.get("keep"))
                remove_ids = [int(i) for i in group.get("remove") or []]
            except (TypeError, ValueError):
                skipped.append({"id": None, "why": "not a whole number"})
                continue
            keep = await loop.run_in_executor(None, self.library.get, keep_id)
            keep_digest = (await loop.run_in_executor(None, finder.digest_of, keep.path)
                           if keep is not None else None)
            for file_id in remove_ids:
                if keep is None or not keep_digest:
                    skipped.append({"id": file_id, "why": "the copy to keep is gone"})
                    continue
                if file_id == keep_id:
                    skipped.append({"id": file_id, "why": "that is the copy to keep"})
                    continue
                record = await loop.run_in_executor(None, self.library.get, file_id)
                if record is None or record.path == keep.path:
                    skipped.append({"id": file_id, "why": "not in the library any more"})
                    continue
                digest = await loop.run_in_executor(None, finder.digest_of, record.path)
                if digest != keep_digest:
                    skipped.append({"id": file_id, "why": "no longer the same file"})
                    continue
                moved = await self._move_to_trash(
                    record, source="duplicates", hold=False, duplicate_of=keep.path)
                if moved is None:
                    skipped.append({"id": file_id, "why": "could not be moved"})
                    continue
                removed_ids.add(file_id)
                removed_paths.add(record.path)
                freed += int(record.size or 0)
        finder.drop(removed_ids)
        if removed_ids:
            _log.info("removed %d duplicate(s), %d bytes", len(removed_ids), freed)
            self.playlist.refresh()
            self.invalidate_stats()
            self._dirty = True
            if any(r.path in removed_paths for r in (getattr(self, "current", None) or [])):
                await self._advance()
        return {"ok": True, "removed": len(removed_ids), "freed": freed,
                "skipped": skipped}

    async def _restore_removed(self, stored_as: str) -> dict[str, Any]:
        """Put a removed picture back where it came from.

        The journal keeps the original full path, so this is a real undo and
        not a drop into some generic inbox: the picture reappears in the
        folder it was taken from, and the next scan indexes it there.
        """
        entry = self.removals.find(str(stored_as or ""))
        if entry is None:
            return {"ok": False, "error": f"nothing removed is called {stored_as!r}"}
        folder = os.path.expanduser(self.config.library.deleted_folder)
        source_path = os.path.join(folder, entry["stored_as"])
        if not os.path.exists(source_path):
            return {"ok": False,
                    "error": f"{entry['stored_as']} is no longer in {folder}"}
        destination = entry.get("original_path") or ""
        if not destination:
            return {"ok": False, "error": "the journal has no original path"}
        # The folder may have been tidied away in the meantime, and something
        # else may have taken the name since.  Neither is a reason to refuse;
        # both are a reason to say where the picture actually ended up.
        os.makedirs(os.path.dirname(destination) or ".", exist_ok=True)
        n = 1
        while os.path.exists(destination):
            stem, ext = os.path.splitext(entry.get("original_path") or "")
            destination = f"{stem}-restored-{n}{ext}" if n > 1 else f"{stem}-restored{ext}"
            n += 1
        try:
            await asyncio.get_running_loop().run_in_executor(
                None, shutil.move, source_path, destination)
        except OSError as exc:
            _log.error("cannot restore %s: %s", source_path, exc)
            return {"ok": False, "error": str(exc)}
        self.removals.mark_restored(entry["stored_as"], destination)
        # Putting a picture back *is* saying it may be shown again, so the
        # hold goes with it.  Without this the restore would move the file and
        # the next scan would quietly hold it out again -- the picture back in
        # its folder and still not on the wall, with nothing to explain it.
        self._release_hold_for(entry)
        _log.info("restored %s to %s", entry["stored_as"], destination)
        if self.scanner is not None:
            await asyncio.get_running_loop().run_in_executor(
                None, self.scanner.rescan_paths, [destination]
            )
        if self.playlist is not None:
            self.playlist.refresh()
        self.invalidate_stats()
        self._dirty = True
        return {"ok": True, "path": destination,
                "moved": destination != entry.get("original_path")}

    def _hold_existing_copies(self, digest: str, size: int) -> int:
        """Hold every indexed file that is the same picture.  Runs in a thread."""
        held = 0
        for file_id, path in self.library.files_sized(size):
            if file_digest(path) != digest:
                continue
            self.library.mark_held(file_id, digest)
            _log.info("%s is the same picture; holding it out too", path)
            held += 1
        return held

    def _backfill_digests(self) -> int:
        """Recognise removals that were recorded before the frame took a
        fingerprint.  Runs once at start, in a thread.

        A picture removed by an older version has no digest in its journal
        line and no row in the held-out list.  Nothing keeps a copy of it out
        of the playlist, and the Removed tab cannot even say so -- there is
        nothing to say it about.  The bytes are still in the trash, which is
        the only reason this can be repaired at all rather than merely
        confessed.

        Only lines in the trash, only lines with no digest: on a frame whose
        journal was always written by this version it reads nothing at all.
        """
        if self.removals is None or self.library is None:
            return 0
        pending = [e for e in self.removals.in_trash() if not e.get("digest")]
        if not pending:
            return 0
        folder = os.path.expanduser(self.config.library.deleted_folder)
        found: dict[str, str] = {}
        for entry in pending:
            stored_as = str(entry.get("stored_as") or "")
            if not stored_as:
                continue
            path = os.path.join(folder, stored_as)
            digest = file_digest(path)
            if not digest:
                # Gone from the folder, or unreadable.  Nothing to repair, and
                # nothing worth a warning: the journal line still explains the
                # removal, which is what it is for.
                continue
            try:
                size = os.path.getsize(path)
            except OSError:
                size = int(entry.get("size") or 0)
            found[stored_as] = digest
            self.library.hold(digest, size=size,
                              path=str(entry.get("original_path") or path),
                              stored_as=stored_as)
            # A copy sitting in the library already has to come off the wall
            # here, because the scan will never look at it: it asks about a
            # file that is new or whose bytes have changed, and a copy that
            # has been indexed all along is neither.
            self._hold_existing_copies(digest, size)
        if found:
            self.removals.set_digests(found)
            _log.info("%d earlier removal(s) can now be recognised by content "
                      "and are held out of the playlist", len(found))
            self.invalidate_stats()
            self._dirty = True
        return len(found)

    def _release_hold_for(self, entry: dict[str, Any]) -> bool:
        """Clear the hold belonging to one journal line, however it is keyed.

        The digest is in the journal from the version that introduced holds
        onwards; a line written before that has none, so the hold is found by
        the name the file was stored under instead.  Both, because a journal
        that outlives the database is the whole point of it.
        """
        if self.library is None:
            return False
        digest = str(entry.get("digest") or "")
        if not digest:
            hold = self.library.hold_by_stored_as(str(entry.get("stored_as") or ""))
            digest = hold["digest"] if hold is not None else ""
        return self.library.release(digest) if digest else False

    async def _release_removed(self, stored_as: str, source: str = "") -> dict[str, Any]:
        """Say that a removed picture may be shown again.

        Nothing else clears a hold.  That is the promise the held-out list
        makes: a picture that was removed does not come back because a sync
        put the file there again, because a backup was restored over the
        folder, or because it arrived once more under a different name -- it
        comes back when somebody says it may.
        """
        entry = None
        if self.removals is not None:
            entry = next(
                (e for e in reversed(self.removals.entries(include_restored=True,
                                                           include_purged=True))
                 if e.get("stored_as") == stored_as), None)
        hold = (self.library.hold_by_stored_as(stored_as)
                if self.library is not None else None)
        if entry is None and hold is None:
            return {"ok": False, "error": f"nothing removed is called {stored_as!r}"}
        released = (self._release_hold_for(entry) if entry is not None
                    else self.library.release(hold["digest"]))
        if not released:
            return {"ok": False, "error": "that picture is not being held out"}
        _log.info("%s may be shown again (asked by %s)", stored_as, source or "internal")
        if self.playlist is not None:
            self.playlist.refresh()
        self.invalidate_stats()
        self._dirty = True
        return {"ok": True, "stored_as": stored_as,
                "size": self.playlist.size if self.playlist is not None else 0}

    async def _purge_removed(self, stored_as: str, source: str = "") -> dict[str, Any]:
        """Delete one removed picture for good, and keep saying it existed.

        The file is unlinked; the journal line is marked ``purged_at`` rather
        than deleted.  That is the whole point of the journal -- it was written
        so that "what happened to that photograph?" has an answer, and an
        answer that disappears the moment somebody empties the trash is not
        one.  So the Removed tab keeps the row, says the file is gone, and
        stops offering to put it back.
        """
        if self.removals is None:
            return {"ok": False, "error": "no removal journal"}
        if not self.config.http.allow_delete and source in ("http", "mqtt"):
            # Same rule as removing: if removal over the network is off, so is
            # deleting for good.  The weaker action cannot be the guarded one.
            _log.warning("refusing to purge %s: removal from the network is off",
                         stored_as)
            return {"ok": False, "error": "removal from the network is off"}
        entry = self.removals.find(str(stored_as or ""))
        if entry is None:
            return {"ok": False, "error": f"nothing removed is called {stored_as!r}"}
        name = str(entry.get("stored_as") or "")
        result = await asyncio.get_running_loop().run_in_executor(
            None, self._unlink_removed, [name])
        self.removals.mark_purged([name])
        self.invalidate_stats()
        self._dirty = True
        missing = name in result["missing"]
        if result["failed"]:
            return {"ok": False, "error": result["failed"][name]}
        _log.info("purged %s%s", name, " (file was already gone)" if missing else "")
        return {"ok": True, "stored_as": name, "deleted": 0 if missing else 1,
                "missing": missing, "freed": result["freed"]}

    async def _empty_trash(self, source: str = "") -> dict[str, Any]:
        """Delete everything in the trash for good, in one pass.

        One journal rewrite for the whole batch rather than one per picture,
        and the unlinking happens off the event loop: the deleted folder is
        often a stick or a share, where four hundred unlinks is seconds, and
        the picture on the wall must not stop while it happens.

        Files in the folder that the frame did not put there are counted and
        left alone.  ``deleted_folder`` is a setting, and a setting can point
        at the wrong place; nothing here deletes a file the journal cannot
        account for.
        """
        if self.removals is None:
            return {"ok": False, "error": "no removal journal"}
        if not self.config.http.allow_delete and source in ("http", "mqtt"):
            _log.warning("refusing to empty the trash: removal from the network is off")
            return {"ok": False, "error": "removal from the network is off"}
        names = [str(e.get("stored_as") or "") for e in self.removals.in_trash()]
        names = [n for n in names if n]
        result = await asyncio.get_running_loop().run_in_executor(
            None, self._unlink_removed, names)
        purged = self.removals.mark_purged(names)
        self.invalidate_stats()
        self._dirty = True
        left = await asyncio.get_running_loop().run_in_executor(
            None, self._unaccounted_in_trash)
        _log.info("emptied the trash: %d file(s) deleted, %d already gone, %d left alone",
                  len(purged) - len(result["missing"]), len(result["missing"]), left)
        return {"ok": True, "purged": len(purged),
                "deleted": len(purged) - len(result["missing"]),
                "missing": len(result["missing"]), "freed": result["freed"],
                "failed": result["failed"], "left_alone": left}

    def _unlink_removed(self, names: list[str]) -> dict[str, Any]:
        """Unlink journal-known files from the deleted folder.  Off the loop.

        ``basename`` on every name and a journal that vouched for it: the names
        come from the journal, but they also come off a URL, and this is the
        one place in the frame that unlinks a file a request asked it to.
        """
        folder = os.path.expanduser(self.config.library.deleted_folder)
        freed, missing, failed = 0, [], {}
        for name in names:
            bare = os.path.basename(name)
            if not bare or bare != name:
                failed[name] = "not a name this frame wrote"
                continue
            path = os.path.join(folder, bare)
            try:
                freed += os.path.getsize(path)
            except OSError:
                pass
            try:
                os.unlink(path)
            except FileNotFoundError:
                # Already gone -- somebody emptied the folder by hand, which is
                # exactly the state this feature exists to tidy up.  Marking
                # the line purged is still the right outcome.
                missing.append(name)
            except OSError as exc:
                _log.error("cannot delete %s: %s", path, exc)
                failed[name] = str(exc)
        return {"freed": freed, "missing": missing, "failed": failed}

    def _unaccounted_in_trash(self) -> int:
        """Files in the deleted folder that no journal line explains."""
        folder = os.path.expanduser(self.config.library.deleted_folder)
        known = {str(e.get("stored_as") or "") for e in self.removals.in_trash()}
        skip = {JOURNAL_NAME, JOURNAL_NAME + ".lock", JOURNAL_NAME + ".tmp"}
        try:
            with os.scandir(folder) as it:
                return sum(1 for e in it
                           if e.is_file() and e.name not in skip and e.name not in known)
        except OSError:
            return 0

    # ------------------------------------------------------------------
    # Display power
    # ------------------------------------------------------------------
    def set_display(self, on: bool) -> None:
        if on == self.display_on:
            return
        self.display_on = on
        if on:
            self._display_on_since = time.monotonic()
        else:
            self._display_off_at = time.monotonic()
        handled = self.backend.set_power(on) if self.backend else False
        if not handled and self.backlight.available:
            self.backlight.set(self.config.display.brightness if on else 0.0)
            handled = True
        if not handled and self.renderer is not None:
            # Last resort: black out in the shader so at least the picture goes.
            self.renderer.brightness = self.config.display.brightness if on else 0.0
        if self.video is not None:
            # A film must not run on in the dark.  It would be over -- or well
            # past the part worth seeing -- by the time anyone looks again, and
            # with sound on it would be playing to an empty room.  Resuming
            # hands the pause back to whoever else may be holding it: a frame
            # paused before the screen went off stays paused after it.
            self.video.pause(not on or self.paused)
        if on:
            # The picture that was up gets a full interval, not the remainder
            # of one that ran out in the dark: whoever just switched the screen
            # on should get to look at it.
            self._next_change_at = time.monotonic() + self.config.slideshow.interval
        self._dirty = True
        _log.info("display %s", "on" if on else "off")

    def apply_power_schedule(self, *, force: bool = False) -> None:
        """Follow the off-schedule without overruling the person in the room.

        This ran every second and simply asserted the schedule's opinion, which
        had two consequences and both of them were wrong.  With no schedule
        configured -- the shipped default -- ``display_should_be_on()`` always
        says yes, so switching the screen off from Home Assistant, the web page
        or the keyboard was undone a second later and the display could not be
        turned off at all.  And with ``power.enabled: false``, the reading most
        people take as "I do not want a schedule", the answer was always no:
        one second after startup the screen went dark and stayed dark.

        A schedule is a thing with edges.  Act on them, and leave the display
        alone in between.
        """
        cfg = self.config.power
        if not cfg.enabled or not self.power.off_schedule:
            self._scheduled_display = None
            return
        wanted = self.power.display_should_be_on()
        if not force and wanted == self._scheduled_display:
            return                       # no edge: a manual switch stands
        self._scheduled_display = wanted
        # An edge of the schedule is a fresh start for the motion sensor too:
        # last night's "off, we are watching a film" is not this morning's.
        self._manual_display_at = None
        if wanted != self.display_on:
            self.set_display(wanted)

    # ------------------------------------------------------------------
    # Motion sensor
    # ------------------------------------------------------------------
    def note_motion(self, detected: bool, now: float | None = None) -> None:
        """What the motion sensor sees right now.  Called by the watcher."""
        now = time.monotonic() if now is None else now
        changed = detected != self._motion_detected
        self._motion_detected = detected
        if detected:
            self._motion_seen_at = now
            self._motion_seen_wall = time.time()
        if changed:
            # Somebody walking in should see the picture now, not at the next
            # one-second tick; and the page's live reading wants the edge.
            if detected:
                self._apply_motion(now)
            self._publish()

    def note_motion_error(self, message: str) -> None:
        if message != self._motion_error:
            self._motion_error = message
            self._publish()

    def _schedule_allows_screen(self) -> bool:
        """Whether the night schedule lets the screen be on at the moment."""
        cfg = self.config.power
        if not cfg.enabled or not self.power.off_schedule:
            return True
        return self.power.display_should_be_on()

    def _motion_quiet_since(self) -> float:
        """When the room last counted as occupied: the last sighting, or the
        moment the screen came on, whichever is later -- a screen switched on
        by hand or by the morning schedule gets a full timeout too."""
        return max(self._motion_seen_at or 0.0, self._display_on_since)

    def _motion_hold(self, now: float) -> float:
        """Seconds the sensor still has to keep its hands off after a manual
        switch; 0 when it may act."""
        if self._manual_display_at is None:
            return 0.0
        hold = max(0.0, float(self.config.motion.manual_minutes)) * 60.0
        return max(0.0, self._manual_display_at + hold - now)

    def _apply_motion(self, now: float | None = None) -> None:
        """Turn the screen on for somebody, and off for an empty room.

        Runs on the maintenance tick right after the night schedule, and at
        once when the sensor sees somebody.  The schedule owns its edges;
        the sensor only acts in between, and only where the schedule allows
        the screen to be on at all.  A switch by hand outranks the sensor for
        ``manual_minutes``.
        """
        cfg = self.config.motion
        if not cfg.enabled:
            return
        now = time.monotonic() if now is None else now
        if self._motion_hold(now) > 0 or not self._schedule_allows_screen():
            return
        if self.display_on:
            idle = float(cfg.idle_minutes) * 60.0
            if idle <= 0 or self._motion_detected:
                return
            if (now - self._motion_quiet_since() >= idle
                    and now - self._display_on_since >= MOTION_MIN_ON_SECONDS):
                _log.info("motion: nobody seen for %.0f minutes, screen off",
                          cfg.idle_minutes)
                self.set_display(False)
                self._publish()
        elif self._motion_detected:
            if (self._display_off_at is not None
                    and now - self._display_off_at < MOTION_REARM_SECONDS):
                return
            _log.info("motion: somebody is here, screen on")
            self.set_display(True)
            self._publish()

    def _motion_payload(self, now: float) -> dict[str, Any]:
        """The sensor, for the page and Home Assistant.  Empty while it is off."""
        cfg = self.config.motion
        if not cfg.enabled:
            return {}
        seen = self._motion_seen_wall
        off_in = None
        idle = float(cfg.idle_minutes) * 60.0
        if self.display_on and idle > 0 and not self._motion_detected:
            off_in = max(idle - (now - self._motion_quiet_since()),
                         MOTION_MIN_ON_SECONDS - (now - self._display_on_since),
                         self._motion_hold(now), 0.0)
            off_in = round(off_in)
        return {
            "pin": int(cfg.pin),
            "detected": self._motion_detected,
            "last_seen_iso": (datetime.fromtimestamp(seen).astimezone().isoformat()
                              if seen else None),
            "last_seen_ago": (round(now - self._motion_seen_at)
                              if self._motion_seen_at is not None else None),
            "off_in": off_in,
            "hold": round(self._motion_hold(now)),
            "error": self._motion_error,
        }

    def set_brightness(self, value: float) -> None:
        value = max(0.0, min(1.0, float(value)))
        self.config.display.brightness = value
        if self.renderer is not None:
            self.renderer.brightness = value
        if self.backlight.available:
            self.backlight.set(value)
        # It is a setting like any other, and a frame that says "no unsaved
        # changes" after the brightness was turned down loses it on restart.
        self._config_dirty = True
        self._dirty = True

    # ------------------------------------------------------------------
    # Background work
    # ------------------------------------------------------------------
    async def _maintenance_loop(self) -> None:
        cfg = self.config
        loop_ = asyncio.get_running_loop()
        self.backups.restart = lambda: self.bus.submit_threadsafe(
            loop_, Command(Action.RESTART, source="restore"))
        # Before the first scan, not after: a removal that only now gets its
        # fingerprint has to be in the held-out list by the time the scan
        # decides what belongs in the playlist.
        try:
            await asyncio.get_running_loop().run_in_executor(
                None, self._backfill_digests)
        except Exception as exc:        # bookkeeping never stops the frame
            _log.warning("could not recognise earlier removals: %s", exc)
        if cfg.library.scan_on_start:
            asyncio.create_task(self._rescan(initial=True))
        if cfg.library.watch and self.scanner is not None:
            loop = asyncio.get_running_loop()

            def on_change(result) -> None:
                loop.call_soon_threadsafe(self._library_changed)

            if not self.scanner.start_watching(on_change):
                _log.info("falling back to periodic rescans every %.0fs",
                          cfg.library.rescan_interval)

        last_scan = time.monotonic()
        last_publish = 0.0
        while not self._stop.is_set():
            await asyncio.sleep(1.0)
            now = time.monotonic()

            self._end_timed_pause(now)
            self.apply_power_schedule()
            self._apply_motion()
            # Only while the screen is meant to be showing something.  On a
            # panel with no DPMS and no backlight, "off" *is* a brightness of
            # zero in the shader -- and this line put it back a second later.
            if self.display_on:
                scheduled = self.power.brightness(
                    default=self.config.display.brightness)
                if (self.renderer is not None
                        and abs(self.renderer.brightness - scheduled) > 0.01):
                    self.renderer.brightness = scheduled
                    self._dirty = True

            self._roll_date_window()

            if now - self._usb_checked_at >= USB_CHECK_SECONDS:
                self._usb_checked_at = now
                await self._check_usb()
                try:
                    await asyncio.get_running_loop().run_in_executor(
                        None, self.backups.look)
                except Exception as exc:    # a bad stick never stops the frame
                    _log.warning("could not look for a backup stick: %s", exc)

            if cfg.library.rescan_interval > 0 and now - last_scan > cfg.library.rescan_interval:
                last_scan = now
                asyncio.create_task(self._rescan())

            # Fill in place names a few at a time.  Nominatim allows one
            # request a second, so a quiet trickle is the only polite way to
            # geocode a library, and it costs nothing once the cache is warm.
            if (self.geocoder is not None and self.scanner is not None
                    and not self._backfilling
                    and now - self._location_backfill_at > 30.0):
                self._location_backfill_at = now
                asyncio.create_task(self._backfill_locations())

            if now - self._fps_window >= 5.0:
                self._fps = self._frames / (now - self._fps_window)
                self._frames = 0
                self._fps_window = now
            if now - last_publish >= 5.0:
                last_publish = now
                self._publish()

    def _roll_date_window(self) -> None:
        """Re-resolve a rolling date filter when the day turns.

        The window is stored as a rule and worked out afresh on every query, so
        nothing is ever *wrong* -- but the selection the playlist is working
        through was built yesterday.  "On this day" in particular would go on
        showing yesterday's anniversary until something else happened to
        refresh it.
        """
        if self.playlist is None or not self.playlist.filters.date_window:
            return
        today = time.strftime("%Y-%m-%d")
        if today == self._window_day:
            return
        self._window_day = today
        self.playlist.refresh()
        _log.info("date filter re-resolved for %s (%d pictures)",
                  today, self.playlist.size)
        self._publish()

    async def _backfill_locations(self) -> None:
        # Nominatim can take ten seconds to answer, or hang; without this guard
        # a new run was started every thirty seconds regardless, and a slow
        # server meant an unbounded pile of overlapping ones.
        if self._backfilling:
            return
        self._backfilling = True
        try:
            resolved = await self.scanner.backfill_locations_async(limit=10)
        except Exception:  # pragma: no cover - network
            return
        finally:
            self._backfilling = False
        if resolved and self.current:
            fresh = self.library.get(self.current[0].id)
            if fresh is not None and fresh.location != self.current[0].location:
                self.current[0] = fresh
                self._build_info_overlay(self.current)
                self._dirty = True

    # ------------------------------------------------------------------
    # A USB stick (library.usb_stick, issue #4)
    # ------------------------------------------------------------------
    def picture_roots(self) -> list[str]:
        """The folders scanned: the picture folders, and the stick's if it is on."""
        return usb.scan_roots(self.config.library.picture_folders,
                              bool(self.config.library.usb_stick), self.usb_mount)

    def _apply_usb_scope(self) -> bool:
        """Play only the stick while one with pictures is in, else leave it out.

        True when that changed what the slideshow plays.
        """
        if self.playlist is None or self.library is None:
            return False
        enabled = bool(self.config.library.usb_stick)
        present = enabled and self._is_mounted(self.usb_mount)
        has_pictures = present and self.library.count_under(self.usb_mount) > 0
        only_under, leave_out = usb.scope(enabled, present, has_pictures, self.usb_mount)
        changed = self.playlist.set_scope(only_under, leave_out)
        if changed:
            _log.info("%s (%d pictures)",
                      "playing the USB stick" if only_under
                      else "playing the picture folders", self.playlist.size)
        return changed

    async def _check_usb(self) -> None:
        """Has a stick been plugged in or pulled out?  Every few seconds.

        inotify cannot tell: a mount is not an event in the folder it lands
        on.  The look is one ``stat`` of the mount point and its parent.
        """
        if not self.config.library.usb_stick or self.library is None:
            return
        present = self._is_mounted(self.usb_mount)
        if present != self._usb_present:
            first = self._usb_present is None
            self._usb_present = present
            if present:
                _log.info("USB stick found at %s", self.usb_mount)
                self._usb_pending = True
            elif not first:
                _log.info("USB stick taken out of %s", self.usb_mount)
                self._usb_pending = False
                if self._apply_usb_scope():
                    on_stick = any(usb.is_under(r.path, self.usb_mount)
                                   for r in (self.current or []))
                    if on_stick:
                        await self._advance()
                    self._publish()
        if self._usb_pending and not self._scanning:
            self._usb_pending = False
            await self._usb_arrived()

    async def _usb_arrived(self) -> None:
        """Index a stick that has just come in, then let it take over.

        Pictures indexed from an earlier stick that are not on this one are
        forgotten first: the stick is mounted, so a missing file really is
        not there (see ``Library.forget_missing_under``).
        """
        if self.library is None or not self._is_mounted(self.usb_mount):
            return
        loop = asyncio.get_running_loop()
        forgotten = await loop.run_in_executor(
            None, self.library.forget_missing_under, self.usb_mount)
        if forgotten:
            _log.info("forgot %d pictures that are not on this stick", forgotten)
        if self._scanning:
            # A scheduled scan started meanwhile; it may have walked the
            # stick's folder before the stick was there.  Go again after it.
            self._usb_pending = True
            return
        await self._rescan()
        if forgotten:
            self._library_changed()
        if self._apply_usb_scope():
            await self._advance()
        self._publish()

    def _mail_arrived(self, paths: list[str]) -> None:
        """Pictures from the mailbox are on disk (called on the loop).

        With the watcher on, inotify has already seen them arrive.  Without
        it they would wait for the next hourly rescan, so ask for one now.
        """
        if not self.config.library.watch:
            self.bus.submit(Command(Action.RESCAN, source="mail"))

    def upload_arrived(self, paths: list[str]) -> None:
        """A picture was uploaded from the web page (called on the loop).

        The same as for mail: with the watcher on, inotify has seen it arrive;
        without it the picture would wait for the next hourly rescan.
        """
        if not self.config.library.watch:
            self.bus.submit(Command(Action.RESCAN, source="upload"))

    def _library_changed(self) -> None:
        if self.playlist is None:
            return
        size_before = self.playlist.size
        self.playlist.refresh()
        self.invalidate_stats()
        _log.info("library updated: %d -> %d pictures", size_before, self.playlist.size)
        if self._placeholder_shown and self.playlist.size:
            self._next_change_at = 0.0
        self._publish()

    async def _rescan(self, *, initial: bool = False) -> None:
        if self.scanner is None or self._scanning:
            return
        self._scanning = True
        self._publish()
        try:
            result = await self.scanner.scan_async()
            if result.added or result.removed or result.updated or initial:
                self._library_changed()
        except Exception:
            _log.exception("library scan failed")
        finally:
            self._scanning = False
            self._publish()

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------
    def state(self) -> State:
        record = self.current[0] if self.current else None
        now = time.monotonic()
        return State(
            running=not self._stop.is_set(),
            paused=self.paused,
            display_on=self.display_on,
            brightness=round(self.renderer.brightness if self.renderer else 1.0, 3),
            transition=self.config.slideshow.transition,
            interval=self.config.slideshow.interval,
            order=self.playlist.order if self.playlist else "shuffle",
            show_info=self.show_info,
            caption_fields=list(self.config.viewer.show_text or []),
            show_clock=self.config.viewer.show_clock,
            playlist_size=self.playlist.size if self.playlist else 0,
            playlist_position=self.playlist.position if self.playlist else 0,
            playlist_round=self.playlist.round if self.playlist else 1,
            playlist_remaining=self.playlist.remaining if self.playlist else 0,
            filters=self._filters_payload(),
            scanning=self._scanning,
            restart_required=sorted(self._restart_needed),
            unsaved_changes=self._config_dirty,
            can_restart=True,
            can_shutdown=self.can_power_off(),
            library=self._library_stats(),
            removed=self._removed_summary(),
            current=self._current_payload(record),
            next_change_in=self._next_change_in(now),
            slide_length=round(self._slide_duration(self.current)
                               if self.current else self.config.slideshow.interval, 1),
            video=self._video_payload(),
            display={
                "backend": self.backend.info.backend if self.backend else "",
                "name": self.backend.info.name if self.backend else "",
                "width": self.backend.width if self.backend else 0,
                "height": self.backend.height if self.backend else 0,
                "rotate": int(getattr(self.renderer, "rotate", 0) or 0),
                "refresh_hz": round(self.backend.info.refresh_hz, 2) if self.backend else 0,
                # One of two screens on this Pi (picframe3.screens): which
                # one, and where the other one's page is.
                "screen": screens.screen_number(),
                "other_port": screens.other_port(self.config),
                # What the web page puts in its header, so that several frames
                # on one network can be told apart.
                "hostname": self._hostname,
            },
            health=self.health.snapshot(),
            network=self.network.snapshot(),
            motion=self._motion_payload(now),
            update=self.updates.snapshot(),
            version=__version__,
            serial=serial_number(),
            uptime=round(now - self.started, 1),
            fps=round(self._fps, 2),
        )

    def _current_payload(self, record: Record | None) -> dict[str, Any]:
        if record is None:
            return {}
        payload = record.as_dict()
        payload["paired_with"] = [r.path for r in self.current[1:]]
        payload["shown_as"] = self._current_fit
        # Pre-formatted for consumers that cannot template: Home Assistant's
        # timestamp sensors want ISO 8601 with an offset, and its attribute
        # cards want a string rather than a list.
        payload["taken_iso"] = (
            datetime.fromtimestamp(record.taken_at).astimezone().isoformat()
            if record.taken_at else None
        )
        payload["tags_text"] = ", ".join(record.tags or ())
        payload["ai_tags"] = self._current_ai_tags(record.id)
        payload["has_position"] = (record.latitude is not None
                                   and record.longitude is not None)
        return payload

    # ------------------------------------------------------------------
    # AI tags
    # ------------------------------------------------------------------
    @property
    def ai_tags(self) -> AiTags:
        """The AI tag store, on whichever library the frame has now."""
        store = getattr(self, "_ai_tags", None)
        if store is None or store.library is not self.library:
            store = self._ai_tags = AiTags(self.library)
        return store

    def tag_languages(self) -> list[str]:
        """The languages an assistant names AI tags in, in order.

        ``mcp.tag_languages`` when it says any; otherwise the caption
        language and English -- the language the owner reads on the frame,
        and the one everybody's assistant writes best.
        """
        wanted: list[str] = []
        for part in str(self.config.mcp.tag_languages or "").replace(";", ",").split(","):
            code = part.strip().lower().replace("_", "-").split("-")[0]
            if 2 <= len(code) <= 3 and code.isalpha() and code not in wanted:
                wanted.append(code)
        if wanted:
            return wanted
        caption = str(self.config.viewer.locale or "").strip()
        code = caption.replace("-", "_").split("_")[0].split(".")[0].lower()
        if 2 <= len(code) <= 3 and code.isalpha():
            wanted.append(code)
        if "en" not in wanted:
            wanted.append("en")
        return wanted

    def _current_ai_tags(self, file_id: int | None) -> list[dict[str, Any]]:
        """The picture on screen's AI tags, cached: the state document is
        rebuilt several times a second and these change only when somebody
        tags something."""
        if file_id is None or self.library is None:
            return []
        store = self.ai_tags
        key = (file_id, store.generation, self.config.mcp.tag_languages,
               self.config.viewer.locale)
        cached = getattr(self, "_ai_tag_cache", None)
        if cached and cached[0] == key:
            return cached[1]
        try:
            tags = store.tags_for([file_id], self.tag_languages()).get(file_id, [])
        except Exception:                           # pragma: no cover - index trouble
            _log.exception("could not read the AI tags of picture %s", file_id)
            tags = []
        tags = [{"id": t["id"], "name": t["name"]} for t in tags]
        self._ai_tag_cache = (key, tags)
        return tags

    def _publish(self) -> None:
        self.bus.publish(self.state())

    # ------------------------------------------------------------------
    def save_config(self, path: str | None = None) -> str:
        """Write the running configuration to disk and clear the dirty flag."""
        target = self.config.save(path) if path else self.config.save()
        self._config_dirty = False
        self._file_order = self.config.slideshow.order
        self.remember_order()
        _log.info("configuration written to %s", target or self.config.source_path)
        return target or self.config.source_path or ""

    def remember_order(self) -> None:
        """Keep the playlist order across a restart, even if never saved."""
        if not self.playlist or not self.library:
            return
        try:
            self.library.set_state(ORDER_STATE_KEY, {
                "order": self.playlist.order, "configured": self._file_order,
            })
        except Exception:                   # pragma: no cover - index unwritable
            _log.exception("could not remember the playlist order")

    def request_stop(self) -> None:
        self._stop.set()

    def request_restart(self) -> None:
        """Come back up with a fresh process.

        Under systemd this is simply a clean exit -- ``Restart=always`` brings
        the unit back a few seconds later, in a fresh cgroup, which is more
        thorough than anything the process could do to itself while holding
        DRM master.  Started by hand, the CLI re-executes instead.
        """
        _log.info("restart requested")
        self.restart_requested = True
        self._stop.set()

    def request_power_off(self) -> None:
        """Stop cleanly, then power the Pi off.

        Not a restart with nothing after it: the frame shuts the slideshow
        down the way it always does and the CLI asks systemd for a power-off
        once the loop has ended, so the Pi is switched off properly and the
        card is never written to after that.  Nothing brings the frame back
        until somebody switches the power on again.
        """
        _log.info("shutdown requested")
        self.power_off_requested = True
        self._stop.set()

    @staticmethod
    def can_power_off() -> bool:
        """Whether there is a systemd here to ask for a power-off.

        Started by hand on a desktop for a demo there is not, and a Shutdown
        button that can only ever report a failure is worse than no button:
        the state document carries this so the web interface can leave it out.
        """
        return shutil.which("systemctl") is not None

    @staticmethod
    def under_systemd() -> bool:
        return bool(os.environ.get("INVOCATION_ID") or os.environ.get("JOURNAL_STREAM"))

    def shutdown(self) -> None:
        _log.info("shutting down")
        self.backups.cancel()
        # Hand the screen back switched on.  Stopping the service during an
        # off-period used to leave the monitor in DPMS-off with no console
        # either, which from the sofa is indistinguishable from a dead Pi.
        if not self.display_on:
            try:
                self.set_display(True)
            except Exception:            # pragma: no cover - driver dependent
                _log.debug("could not switch the display back on", exc_info=True)
        self._stop_video()
        if self.video is not None:
            self.video.close()
        if self.loader is not None:
            self.loader.close()
        if self.scanner is not None:
            self.scanner.close()
        if self.geocoder is not None:
            self.geocoder.close()
        if self.renderer is not None:
            self.renderer.close()
        if self.backend is not None:
            self.backend.close()
        if self.library is not None:
            self.library.close()
