"""A motion or presence sensor on the GPIO header.

Configured in the ``motion:`` section.  A PIR (HC-SR501) or the digital OUT of
an mmWave presence module (LD2410) goes on one BCM pin; gpiozero reads it, the
same way it reads the GPIO buttons, so a normal install needs nothing new.

This module only *watches*.  It tells the frame what the sensor sees, a few
times a second, and nothing else; whether that turns the screen on or off is
decided in ``PicFrame._apply_motion``, beside the night schedule, where the
schedule, the manual switch and the timeouts are all in view.  That keeps the
watcher small enough to test with a fake sensor and the decision in one place.

Every setting is live.  The watcher runs whether the sensor is enabled or
not, and claims the pin again whenever ``enabled``, ``pin`` or
``active_high`` change, so ticking the box on the settings page and waving at
the sensor is the whole setup.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from ..install import install_hint

_log = logging.getLogger(__name__)

#: How often the sensor is read.  A PIR holds its output high for seconds and
#: an mmWave module for as long as somebody is there, so this is plenty, and
#: polling keeps the reading on the frame's own event loop -- no callbacks
#: from gpiozero's thread.
POLL_SECONDS = 0.2
#: How often a disabled watcher looks at the settings again.
IDLE_SECONDS = 1.0


def gpio_sensor(pin: int, active_high: bool) -> Any:
    """A gpiozero ``MotionSensor`` on ``pin``.

    Pulled the other way from its active level, so a sensor that comes loose
    reads as "nobody there" rather than as noise that wakes the screen at
    random.
    """
    try:
        from gpiozero import MotionSensor
    except ImportError as exc:
        raise RuntimeError(
            f"the motion sensor needs gpiozero ({install_hint('gpio')})"
        ) from exc
    return MotionSensor(int(pin), pull_up=not active_high)


class MotionWatcher:
    def __init__(self, app, factory: Callable[[int, bool], Any] = gpio_sensor):
        self.app = app
        self.factory = factory
        self._sensor: Any = None
        self._claimed: tuple[int, bool] | None = None

    def _wanted(self) -> tuple[int, bool] | None:
        cfg = self.app.config.motion
        if not cfg.enabled:
            return None
        return (int(cfg.pin), bool(cfg.active_high))

    def _release(self) -> None:
        if self._sensor is not None:
            try:
                self._sensor.close()
            except Exception:  # pragma: no cover - gpiozero tidying up
                pass
        self._sensor = None

    def _claim(self, wanted: tuple[int, bool]) -> None:
        pin, active_high = wanted
        buttons = {int(p) for p in (self.app.config.input.gpio_buttons or {}).values()
                   if str(p).strip().lstrip("-").isdigit()}
        if pin in buttons:
            self._fail(f"GPIO {pin} is already a button; choose another pin "
                       "for the motion sensor")
            return
        try:
            self._sensor = self.factory(pin, active_high)
        except Exception as exc:
            self._fail(f"cannot read the motion sensor on GPIO {pin}: {exc}")
            return
        _log.info("motion sensor on GPIO %s", pin)
        self.app.note_motion_error("")

    def _fail(self, message: str) -> None:
        # Said once per configuration, not on every poll: a sensor on the wrong
        # pin must not fill the journal on the SD card.
        _log.error("%s", message)
        self.app.note_motion_error(message)

    def step(self) -> None:
        """One look at the settings and the sensor.  ``run`` calls this."""
        wanted = self._wanted()
        if wanted != self._claimed:
            self._release()
            self._claimed = wanted
            self.app.note_motion(False)
            self.app.note_motion_error("")
            if wanted is not None:
                self._claim(wanted)
            # The page's live panel shows the change now, not at the next
            # five-second heartbeat.
            self.app._publish()
        if self._sensor is None:
            return
        try:
            seen = bool(self._sensor.motion_detected)
        except Exception as exc:  # pragma: no cover - a sensor torn off the header
            self._release()
            self._fail(f"lost the motion sensor: {exc}")
            return
        self.app.note_motion(seen)

    async def run(self) -> None:
        try:
            while True:
                self.step()
                await asyncio.sleep(POLL_SECONDS if self._claimed else IDLE_SECONDS)
        finally:
            self._release()
