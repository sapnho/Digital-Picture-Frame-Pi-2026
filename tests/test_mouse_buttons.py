"""What the two mouse buttons do (#35)."""

import asyncio
from types import SimpleNamespace

import pytest

from picframe3.config import InputConfig
from picframe3.events import Action

ecodes = pytest.importorskip("evdev").ecodes

from picframe3.control.inputs import Gesture, InputWatcher  # noqa: E402


def press(code, *, kind="mouse", display_on=True, value=1, **settings):
    """Press one button and return the actions the frame was asked for."""
    sent = []
    app = SimpleNamespace(display_on=display_on,
                          bus=SimpleNamespace(submit=lambda c: sent.append(c.action)))
    watcher = InputWatcher(app, InputConfig(**{"mouse": True, **settings}))
    event = SimpleNamespace(code=code, value=value)
    asyncio.run(watcher._on_key(event, kind, Gesture()))
    return sent


def test_out_of_the_box_the_buttons_do_what_they_always_did():
    assert press(ecodes.BTN_LEFT) == [Action.NEXT]
    assert press(ecodes.BTN_RIGHT) == [Action.PREVIOUS]


def test_left_goes_back_and_right_pauses():
    chosen = {"mouse_left": "previous", "mouse_right": "pause"}
    assert press(ecodes.BTN_LEFT, **chosen) == [Action.PREVIOUS]
    # A button has no second half to resume with, so pause must toggle.
    assert press(ecodes.BTN_RIGHT, **chosen) == [Action.TOGGLE_PAUSE]


def test_only_the_press_counts_not_the_release():
    assert press(ecodes.BTN_LEFT, value=0) == []


def test_a_button_set_to_nothing_does_nothing():
    assert press(ecodes.BTN_LEFT, mouse_left="none") == []


@pytest.mark.parametrize("button", [ecodes.BTN_LEFT, ecodes.BTN_RIGHT])
def test_a_click_on_a_dark_screen_only_wakes_it(button):
    assert press(button, display_on=False) == [Action.DISPLAY_ON]


def test_a_keyboards_touchpad_is_quiet_while_the_mouse_is_off():
    assert press(ecodes.BTN_LEFT, kind="keyboard", mouse=False) == []
    assert press(ecodes.BTN_LEFT, kind="keyboard") == [Action.NEXT]


def test_a_finger_on_a_touchscreen_is_not_a_click():
    assert press(ecodes.BTN_TOUCH, kind="touch") == []
