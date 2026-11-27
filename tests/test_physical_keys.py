"""A key or button bound to ``pause`` must be able to start the frame again."""

from picframe3.config import InputConfig
from picframe3.control.inputs import InputWatcher
from picframe3.events import Action, physical_action


def test_pause_toggles_in_the_room():
    assert physical_action(Action.PAUSE) is Action.TOGGLE_PAUSE


def test_other_actions_are_left_alone():
    for action in (Action.RESUME, Action.NEXT, Action.TOGGLE_PAUSE, Action.DELETE):
        assert physical_action(action) is action


def test_shipped_keymap_p_toggles():
    watcher = InputWatcher.__new__(InputWatcher)   # skip the evdev import
    watcher.config = InputConfig()
    keymap = watcher._build_keymap()
    assert keymap["KEY_P"] is Action.TOGGLE_PAUSE


def test_old_config_with_pause_and_resume_keys():
    # What the reader wrote into his config to get going again: both work.
    watcher = InputWatcher.__new__(InputWatcher)
    watcher.config = InputConfig(keymap={"pause": ["KEY_P"], "resume": ["KEY_R"]})
    keymap = watcher._build_keymap()
    assert keymap["KEY_P"] is Action.TOGGLE_PAUSE
    assert keymap["KEY_R"] is Action.RESUME
