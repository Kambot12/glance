"""HotkeyListener startup reporting.

pynput builds its event tap inside the listener thread, so a failure there
(observed here as a pyobjc lazy-import race on AXIsProcessTrusted) kills the
thread while GlobalHotKeys.start() returns normally. start() used to report
success for an already dead listener, leaving the app claiming hotkeys worked.
"""
import sys
import threading

import pytest

from glance import hotkeys as hk
from glance.config import AppConfig, ModeConfig
from glance.models import Event


@pytest.fixture
def cfg():
    return AppConfig(
        modes=[
            ModeConfig(name="summarize", hotkey="<cmd>+<shift>+1", system_prompt="s"),
        ]
    )


class _DyingListener(threading.Thread):
    """A listener whose thread raises the moment it starts, like the real one."""

    def __init__(self, mapping):
        super().__init__(daemon=True)
        self.mapping = mapping

    def run(self):
        raise KeyError("AXIsProcessTrusted")

    def stop(self):
        pass


class _LiveListener(threading.Thread):
    def __init__(self, mapping):
        super().__init__(daemon=True)
        self.mapping = mapping
        self._stop = threading.Event()

    def run(self):
        self._stop.wait()

    def stop(self):
        self._stop.set()


@pytest.fixture(autouse=True)
def _quiet_threads(monkeypatch):
    # the dying listener's traceback is expected; keep it out of the report
    monkeypatch.setattr(threading, "excepthook", lambda args: None)


def _patch(monkeypatch, cls):
    import pynput.keyboard

    monkeypatch.setattr(pynput.keyboard, "GlobalHotKeys", cls)


def test_start_reports_failure_when_listener_thread_dies(cfg, monkeypatch):
    _patch(monkeypatch, _DyingListener)
    listener = hk.HotkeyListener(cfg, lambda ev: None)
    assert listener.start() is False
    # and it must not keep a handle to the corpse, so stop() stays safe
    assert listener._listener is None
    listener.stop()


def test_start_reports_success_for_a_live_listener(cfg, monkeypatch):
    _patch(monkeypatch, _LiveListener)
    listener = hk.HotkeyListener(cfg, lambda ev: None)
    assert listener.start() is True
    assert listener._listener.is_alive()
    listener.stop()


def test_start_survives_a_constructor_raise(cfg, monkeypatch):
    def boom(mapping):
        raise RuntimeError("tap refused")

    _patch(monkeypatch, boom)
    listener = hk.HotkeyListener(cfg, lambda ev: None)
    assert listener.start() is False
    assert listener._listener is None


def test_registered_mapping_covers_modes_pause_and_panel_toggle(cfg, monkeypatch):
    seen = {}

    class Capture(_LiveListener):
        def __init__(self, mapping):
            super().__init__(mapping)
            seen.update(mapping)

    _patch(monkeypatch, Capture)
    listener = hk.HotkeyListener(cfg, lambda ev: None)
    assert listener.start() is True
    assert set(seen) == {
        cfg.modes[0].hotkey,  # <cmd>+<shift>+1, or <ctrl>+<alt>+1 on Windows
        cfg.pause_hotkey,
        cfg.hud.toggle_hotkey,
    }
    listener.stop()


def test_callback_submits_the_right_event(cfg, monkeypatch):
    got = []
    captured = {}

    class Capture(_LiveListener):
        def __init__(self, mapping):
            super().__init__(mapping)
            captured.update(mapping)

    _patch(monkeypatch, Capture)
    listener = hk.HotkeyListener(cfg, got.append)
    assert listener.start() is True

    captured[cfg.modes[0].hotkey]()
    captured[cfg.pause_hotkey]()
    listener.stop()

    assert got == [
        Event(kind="mode", mode="summarize", manual=True),
        Event(kind="pause"),
    ]


# ------------------------------------------------- keycode context priming --
def test_priming_caches_the_layout_and_patches_both_modules():
    """pynput opens keycode_context() on its listener thread, which calls
    Carbon Text Services. Once Qt's run loop is up, HIToolbox asserts those
    are main-queue only and SIGTRAPs the process - so glance crashed on launch
    whenever --hud and hotkeys were both on. Priming moves that call to the
    main thread and hands the listener a cached value."""
    import platform

    if platform.system() != "Darwin":
        pytest.skip("macOS only")

    from pynput._util import darwin as pdarwin
    from pynput.keyboard import _darwin as pkeyboard

    assert hk.prime_keycode_context() is True

    # both modules must be patched: keyboard/_darwin imports the name directly
    assert pdarwin.keycode_context is pkeyboard.keycode_context

    with pdarwin.keycode_context() as ctx:
        keyboard_type, layout = ctx
    assert isinstance(keyboard_type, int)
    assert layout is None or isinstance(layout, bytes)


def test_priming_is_idempotent():
    import platform

    if platform.system() != "Darwin":
        pytest.skip("macOS only")
    assert hk.prime_keycode_context() is True
    assert hk.prime_keycode_context() is True


def test_priming_never_raises_even_if_pynput_changes(monkeypatch):
    """A pynput internal moving must degrade to a warning, not a failed start."""
    import platform

    if platform.system() != "Darwin":
        pytest.skip("macOS only")
    from pynput._util import darwin as pdarwin

    monkeypatch.setattr(pdarwin, "_glance_primed", False, raising=False)
    monkeypatch.setattr(
        pdarwin, "keycode_context",
        lambda: (_ for _ in ()).throw(AttributeError("moved")),
    )
    assert hk.prime_keycode_context() is False


# ------------------------------------------------------- Windows AltGr ---
@pytest.mark.skipif(sys.platform != "win32", reason="AltGr handling is Windows-only")
@pytest.mark.parametrize(
    "keys",
    [
        ("ctrl_l", "alt_l"),
        ("ctrl_r", "alt_gr"),   # both right-hand keys: never fired before
        ("ctrl_l", "alt_gr"),
    ],
)
def test_right_alt_counts_as_alt_on_windows(keys):
    """The key events here are the ones a real keyboard produced on Windows 11."""
    from pynput import keyboard

    fired = []
    cls = hk.altgr_as_alt(keyboard.GlobalHotKeys, keyboard.Key)
    listener = cls({"<ctrl>+<alt>+1": lambda: fired.append(True)})  # never started
    for name in keys:
        listener._on_press(getattr(keyboard.Key, name), False)
    listener._on_press(keyboard.KeyCode(vk=49, _scan=2), False)
    assert fired == [True]


@pytest.mark.skipif(sys.platform != "win32", reason="AltGr handling is Windows-only")
def test_injected_keys_still_never_fire():
    from pynput import keyboard

    fired = []
    cls = hk.altgr_as_alt(keyboard.GlobalHotKeys, keyboard.Key)
    listener = cls({"<ctrl>+<alt>+1": lambda: fired.append(True)})
    for key in (keyboard.Key.ctrl_l, keyboard.Key.alt_gr, keyboard.KeyCode(vk=49, _scan=2)):
        listener._on_press(key, True)
    assert fired == []
