"""The motion sensor: on for somebody, off for an empty room, and never in the way.

The watcher is tested with a fake sensor, the policy with a frame whose clock
is passed in, so nothing here needs a Raspberry Pi or a person walking about.
"""

import time

import pytest

from picframe3 import uischema
from picframe3.app import MOTION_MIN_ON_SECONDS, MOTION_REARM_SECONDS, PicFrame
from picframe3.config import Config
from picframe3.control.motion import MotionWatcher
from picframe3.events import Action, Command


def _frame(**motion) -> PicFrame:
    cfg = Config()
    cfg.motion.enabled = True
    for key, value in motion.items():
        setattr(cfg.motion, key, value)
    frame = PicFrame(cfg)
    frame._publish = lambda: None            # no listeners in these tests
    return frame


def _empty_room(frame: PicFrame, minutes: float) -> float:
    """Wind the frame's clock: the screen came on, nobody has been seen since."""
    start = 1000.0
    frame._display_on_since = start
    frame._motion_seen_at = None
    return start + minutes * 60.0


# -- the policy --------------------------------------------------------------

def test_an_empty_room_turns_the_screen_off_after_the_timeout():
    frame = _frame(idle_minutes=10)
    frame._apply_motion(_empty_room(frame, 9.9))
    assert frame.display_on is True
    frame._apply_motion(_empty_room(frame, 10.0))
    assert frame.display_on is False


def test_somebody_walking_in_turns_it_back_on():
    frame = _frame(idle_minutes=10)
    now = _empty_room(frame, 10)
    frame._apply_motion(now)
    assert frame.display_on is False
    frame._display_off_at = now - MOTION_REARM_SECONDS - 1
    frame.note_motion(True, now)
    assert frame.display_on is True


def test_the_person_who_just_left_does_not_wake_it_again():
    frame = _frame()
    frame.set_display(False)
    # A round clock, not the runner's: with time.monotonic() at, say, 1234.56
    # seconds, (off_at + 10) - off_at comes out a hair under 10 about one run
    # in two hundred, and the re-arm check rightly says "not yet".
    frame._display_off_at = 1000.0
    frame.note_motion(True, frame._display_off_at + 1)
    assert frame.display_on is False, "re-armed too soon"
    frame._apply_motion(frame._display_off_at + MOTION_REARM_SECONDS)
    assert frame.display_on is True


def test_somebody_standing_still_in_front_of_it_keeps_it_on():
    """An mmWave module holds its output high for as long as somebody is
    there, however long that is."""
    frame = _frame(idle_minutes=1)
    now = _empty_room(frame, 60)
    frame._motion_detected = True
    frame._apply_motion(now)
    assert frame.display_on is True


def test_a_sighting_restarts_the_countdown():
    frame = _frame(idle_minutes=10)
    now = _empty_room(frame, 30)
    frame._motion_seen_at = now - 5 * 60            # five minutes ago
    frame._apply_motion(now)
    assert frame.display_on is True


def test_once_woken_it_stays_on_for_a_while_even_with_a_short_timeout():
    frame = _frame(idle_minutes=0.1)                # six seconds
    now = 1000.0
    frame._display_on_since = now
    frame._apply_motion(now + 30)
    assert frame.display_on is True
    frame._apply_motion(now + MOTION_MIN_ON_SECONDS)
    assert frame.display_on is False


def test_a_timeout_of_nought_only_ever_turns_the_screen_on():
    frame = _frame(idle_minutes=0)
    frame._apply_motion(_empty_room(frame, 24 * 60))
    assert frame.display_on is True


def test_switched_off_the_sensor_does_nothing():
    frame = _frame(idle_minutes=1)
    frame.config.motion.enabled = False
    frame._apply_motion(_empty_room(frame, 60))
    assert frame.display_on is True
    frame.set_display(False)
    frame.note_motion(True, time.monotonic() + 60)
    assert frame.display_on is False


# -- a person outranks the sensor --------------------------------------------

@pytest.mark.parametrize("source", ["http", "mqtt", "input", "gpio"])
async def test_switched_off_by_hand_it_stays_off_when_somebody_moves(source):
    """"Off, we are watching a film" holds for manual_minutes."""
    frame = _frame(manual_minutes=30)
    await frame.handle(Command(Action.DISPLAY_OFF, source=source))
    assert frame.display_on is False
    switched = frame._manual_display_at
    frame.note_motion(True, switched + 29 * 60)
    assert frame.display_on is False
    frame._apply_motion(switched + 30 * 60)
    assert frame.display_on is True


async def test_switched_on_by_hand_it_is_not_turned_off_under_somebody():
    frame = _frame(idle_minutes=1, manual_minutes=30)
    frame.set_display(False)
    await frame.handle(Command(Action.DISPLAY_ON, source="http"))
    switched = frame._manual_display_at
    frame._apply_motion(switched + 20 * 60)
    assert frame.display_on is True
    frame._apply_motion(switched + 31 * 60)
    assert frame.display_on is False


def test_an_edge_of_the_schedule_clears_the_manual_hold():
    frame = _frame()
    frame.config.power.schedule = frame.power.off_schedule = {"all": ["23:00-07:00"]}
    frame._manual_display_at = time.monotonic()
    frame.power.display_should_be_on = lambda: True
    frame.apply_power_schedule()                    # morning
    assert frame._manual_display_at is None


# -- the night schedule always wins ------------------------------------------

def test_motion_does_not_wake_the_screen_in_a_sleep_period():
    frame = _frame()
    frame.config.power.schedule = frame.power.off_schedule = {"all": ["23:00-07:00"]}
    frame.power.display_should_be_on = lambda: False
    frame.set_display(False)
    frame.note_motion(True, frame._display_off_at + 3600)
    assert frame.display_on is False


def test_with_the_schedule_switched_off_motion_works_all_day():
    """`power.enabled: false` means "no schedule", which is not "never on"."""
    frame = _frame()
    frame.config.power.enabled = False
    frame.config.power.schedule = {"all": ["00:00-23:59"]}
    frame.set_display(False)
    frame.note_motion(True, frame._display_off_at + 60)
    assert frame.display_on is True


# -- what the page and Home Assistant see ------------------------------------

def test_the_state_says_what_the_sensor_sees_and_what_comes_next():
    frame = _frame(idle_minutes=10, pin=4)
    assert frame.state().motion["detected"] is False
    assert frame.state().motion["last_seen_iso"] is None
    now = time.monotonic()
    frame.note_motion(True, now)
    payload = frame._motion_payload(now)
    assert payload["detected"] is True and payload["pin"] == 4
    assert payload["last_seen_iso"] and payload["off_in"] is None
    frame.note_motion(False, now)
    assert frame._motion_payload(now + 60)["off_in"] == 9 * 60


def test_the_state_is_empty_while_the_sensor_is_off():
    frame = PicFrame(Config())
    assert frame.state().motion == {}


# -- the watcher -------------------------------------------------------------

class _Sensor:
    def __init__(self, pin, active_high):
        self.pin, self.active_high = pin, active_high
        self.motion_detected = False
        self.closed = False

    def close(self):
        self.closed = True


class _Factory:
    def __init__(self, fail=None):
        self.made = []
        self.fail = fail

    def __call__(self, pin, active_high):
        if self.fail:
            raise self.fail
        self.made.append(_Sensor(pin, active_high))
        return self.made[-1]


def test_the_watcher_passes_on_what_the_sensor_sees():
    frame, factory = _frame(), _Factory()
    watcher = MotionWatcher(frame, factory)
    watcher.step()
    assert len(factory.made) == 1 and factory.made[0].pin == 4
    factory.made[0].motion_detected = True
    watcher.step()
    assert frame._motion_detected is True and frame._motion_seen_at is not None


def test_ticking_the_box_claims_the_pin_and_unticking_lets_it_go():
    frame, factory = _frame(), _Factory()
    frame.config.motion.enabled = False
    watcher = MotionWatcher(frame, factory)
    watcher.step()
    assert factory.made == []
    frame.config.motion.enabled = True
    watcher.step()
    assert len(factory.made) == 1
    frame.config.motion.enabled = False
    watcher.step()
    assert factory.made[0].closed


def test_a_new_pin_is_claimed_without_a_restart():
    frame, factory = _frame(), _Factory()
    watcher = MotionWatcher(frame, factory)
    watcher.step()
    frame.config.motion.pin = 23
    watcher.step()
    assert factory.made[0].closed and factory.made[1].pin == 23


def test_a_pin_that_is_already_a_button_is_refused_once(caplog):
    frame, factory = _frame(pin=17), _Factory()
    frame.config.input.gpio_buttons = {"next": 17}
    watcher = MotionWatcher(frame, factory)
    with caplog.at_level("ERROR"):
        for _ in range(50):
            watcher.step()
    assert factory.made == []
    assert "already a button" in frame._motion_error
    assert len([r for r in caplog.records if "already a button" in r.getMessage()]) == 1


def test_a_sensor_that_cannot_be_read_does_not_stop_the_frame(caplog):
    frame = _frame()
    watcher = MotionWatcher(frame, _Factory(fail=OSError("GPIO busy")))
    with caplog.at_level("ERROR"):
        for _ in range(50):
            watcher.step()
    assert "GPIO busy" in frame._motion_error
    assert len([r for r in caplog.records if "GPIO busy" in r.getMessage()]) == 1


# -- the settings ------------------------------------------------------------

def test_every_motion_setting_takes_effect_without_a_restart():
    for key in ("motion.enabled", "motion.pin", "motion.active_high",
                "motion.idle_minutes", "motion.manual_minutes"):
        assert not uischema.needs_restart(key), key


def test_the_card_says_what_the_sensor_does():
    config = Config()
    said = {job["name"]: job["state"] for job in uischema.jobs(config)}
    assert said["motion"].startswith("Off")
    config.motion.enabled = True
    said = {job["name"]: job["state"] for job in uischema.jobs(config)}
    assert "GPIO 4" in said["motion"] and "10 quiet minutes" in said["motion"]
    config.motion.idle_minutes = 0
    said = {job["name"]: job["state"] for job in uischema.jobs(config)}
    assert "only turns the screen on" in said["motion"]


def test_a_nonsense_pin_is_clamped_to_the_header():
    config = Config()
    assert config.set("motion.pin", 99) == 27


# -- GPIO buttons wake the screen too ----------------------------------------

def test_a_gpio_button_only_wakes_a_dark_screen(monkeypatch):
    """`input.wake_on_input` used to be honoured by keys and taps only."""
    import asyncio
    import sys
    import types

    from picframe3.control.gpio import GpioButtons

    made = []

    class Button:
        def __init__(self, pin, **kwargs):
            self.when_pressed = None
            made.append(self)

        def close(self):
            pass

    monkeypatch.setitem(sys.modules, "gpiozero", types.SimpleNamespace(Button=Button))
    frame = _frame()
    frame.config.input.gpio_buttons = {"next": 17}
    sent = []
    frame.bus.submit_threadsafe = lambda loop, command: sent.append(command.action)

    async def press():
        task = asyncio.create_task(GpioButtons(frame, frame.config.input).run())
        await asyncio.sleep(0)
        made[0].when_pressed()
        frame.display_on = False
        made[0].when_pressed()
        task.cancel()

    asyncio.run(press())
    assert sent == [Action.NEXT, Action.DISPLAY_ON]
