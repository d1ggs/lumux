"""Standby GAction: lights dark during an external pause, restored after.

Driven over D-Bus by scripts (e.g. on Steam Remote Play session start/end),
so it must be idempotent and must not stomp on a mode the user picked by
hand while standby was on.
"""

from unittest.mock import patch

from gi.repository import Gio, GLib

from lumux.__main__ import LumuxApp
from lumux.mode_manager import Mode


class FakeModeManager:
    def __init__(self, mode):
        self.current_mode = mode
        self.enter_calls = 0
        self.video_switches = 0
        self.reading_switches = 0

    def get_current_mode(self):
        return self.current_mode

    def enter_standby(self):
        self.enter_calls += 1
        before = self.current_mode
        self.current_mode = Mode.OFF
        return before

    def is_video_active(self):
        return self.current_mode == Mode.VIDEO

    def switch_to_video(self):
        self.video_switches += 1
        self.current_mode = Mode.VIDEO
        return True

    def switch_to_reading(self):
        self.reading_switches += 1
        self.current_mode = Mode.READING
        return True


class FakeAppContext:
    def __init__(self, mode_manager):
        self.mode_manager = mode_manager


def make_app(mode_manager):
    app = LumuxApp.__new__(LumuxApp)  # skip Adw.Application init
    app.app_context = FakeAppContext(mode_manager)
    app._standby_resume_mode = Mode.OFF
    app._wake_resume_attempts = 0
    action = Gio.SimpleAction.new_stateful(
        "standby", GLib.VariantType.new("b"), GLib.Variant.new_boolean(False)
    )
    action.connect("change-state", app._on_standby_change_state)
    return app, action


def set_standby(action, on):
    """Request a state change and run any resume timer it arms right away."""
    scheduled = []

    def fake_timeout_add_seconds(secs, fn):
        scheduled.append(fn)
        return 1

    with patch("lumux.__main__.GLib.timeout_add_seconds", fake_timeout_add_seconds):
        action.change_state(GLib.Variant.new_boolean(on))
        while scheduled:
            fn = scheduled.pop(0)
            if fn():
                scheduled.append(fn)


def test_standby_darkens_then_restores_video_sync():
    mm = FakeModeManager(Mode.VIDEO)
    app, action = make_app(mm)

    set_standby(action, True)
    assert mm.enter_calls == 1
    assert mm.current_mode == Mode.OFF
    assert action.get_state().get_boolean() is True

    set_standby(action, False)
    assert mm.video_switches == 1
    assert mm.current_mode == Mode.VIDEO
    assert action.get_state().get_boolean() is False


def test_standby_is_idempotent():
    mm = FakeModeManager(Mode.VIDEO)
    app, action = make_app(mm)

    set_standby(action, True)
    set_standby(action, True)
    assert mm.enter_calls == 1

    set_standby(action, False)
    set_standby(action, False)
    assert mm.video_switches == 1


def test_standby_from_off_restores_nothing():
    mm = FakeModeManager(Mode.OFF)
    app, action = make_app(mm)

    set_standby(action, True)
    set_standby(action, False)

    assert mm.video_switches == 0
    assert mm.reading_switches == 0
    assert mm.current_mode == Mode.OFF


def test_standby_restores_reading_mode():
    mm = FakeModeManager(Mode.READING)
    app, action = make_app(mm)

    set_standby(action, True)
    set_standby(action, False)

    assert mm.reading_switches == 1
    assert mm.current_mode == Mode.READING


def test_standby_exit_does_not_override_a_mode_picked_meanwhile():
    """If the user switched to reading mode by hand during standby, leaving
    standby must not yank the lights back to video sync."""
    mm = FakeModeManager(Mode.VIDEO)
    app, action = make_app(mm)

    set_standby(action, True)
    mm.current_mode = Mode.READING  # user's own choice while in standby
    set_standby(action, False)

    assert mm.video_switches == 0
    assert mm.current_mode == Mode.READING
