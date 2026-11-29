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
    # These cover the pynput path (macOS/Linux); Windows uses RegisterHotKey.
    monkeypatch.setattr(hk.platform, "system", lambda: "Darwin")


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
        cfg.hud.clickthrough_hotkey,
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


# ------------------------------------------------- Windows RegisterHotKey ---
from glance import hotkeys_win as hw  # noqa: E402  (pure parsing works anywhere)

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="RegisterHotKey is Windows-only")


@pytest.mark.parametrize(
    "combo,expected",
    [
        ("<ctrl>+<alt>+1", (hw.MOD_CONTROL | hw.MOD_ALT, 0x31)),
        ("<ctrl>+<alt>+0", (hw.MOD_CONTROL | hw.MOD_ALT, 0x30)),
        ("<ctrl>+<shift>+g", (hw.MOD_CONTROL | hw.MOD_SHIFT, ord("G"))),
        ("<cmd>+<f9>", (hw.MOD_WIN, 0x78)),
        ("<ctrl>+<alt>+.", (hw.MOD_CONTROL | hw.MOD_ALT, 0xBE)),  # via VkKeyScan
    ],
)
def test_pynput_syntax_maps_to_register_hotkey(combo, expected):
    fake_scan = {".": 0xBE}.get  # US layout: '.' is VK_OEM_PERIOD, no Shift
    assert hw.parse(combo, vk_scan=fake_scan) == expected


def test_a_shifted_character_adds_shift():
    assert hw.parse("<ctrl>+?", vk_scan=lambda c: 0x1BF) == (hw.MOD_CONTROL | hw.MOD_SHIFT, 0xBF)


@pytest.mark.parametrize("bad", ["<ctrl>+<alt>", "<ctrl>+<nope>+1", "<ctrl>+ab"])
def test_unreadable_combos_are_rejected(bad):
    with pytest.raises(ValueError):
        hw.parse(bad)


def _press(*vks):
    """Inject a key chord the way a keyboard would: down in order, up reversed.

    RegisterHotKey, unlike pynput's hook, also answers injected input - which
    is what makes this end-to-end test possible at all.
    """
    import ctypes

    KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP = 0x1, 0x2
    extended = {0xA3, 0xA5}  # right Ctrl, right Alt
    u = ctypes.WinDLL("user32")
    for vk in vks:
        u.keybd_event(vk, 0, KEYEVENTF_EXTENDEDKEY if vk in extended else 0, 0)
    for vk in reversed(vks):
        u.keybd_event(vk, 0, (KEYEVENTF_EXTENDEDKEY if vk in extended else 0) | KEYEVENTF_KEYUP, 0)


#: Far from anything glance or Windows binds, so the test cannot fire either.
TEST_COMBO = "<ctrl>+<alt>+<shift>+<f9>"
VK_F9, VK_LCONTROL, VK_RCONTROL, VK_LMENU, VK_RMENU, VK_LSHIFT = 0x78, 0xA2, 0xA3, 0xA4, 0xA5, 0xA0


@windows_only
@pytest.mark.parametrize(
    "chord",
    [
        (VK_LCONTROL, VK_LMENU, VK_LSHIFT, VK_F9),
        (VK_RCONTROL, VK_RMENU, VK_LSHIFT, VK_F9),  # right-hand Ctrl + Alt
    ],
)
def test_a_registered_hotkey_fires_once_per_press(chord):
    import time

    fired = threading.Event()
    count = []

    def cb():
        count.append(1)
        fired.set()

    listener = hw.WinHotkeys({TEST_COMBO: cb})
    listener.start()
    try:
        assert listener.wait_ready() and listener.registered == [TEST_COMBO]
        _press(*chord)
        assert fired.wait(3), "Windows never delivered WM_HOTKEY"
        time.sleep(0.3)
        assert count == [1]
    finally:
        listener.stop()
    assert not listener.is_alive()


@windows_only
def test_a_combo_owned_elsewhere_is_reported_not_silently_dead():
    first = hw.WinHotkeys({TEST_COMBO: lambda: None})
    first.start()
    first.wait_ready()
    second = hw.WinHotkeys({TEST_COMBO: lambda: None})
    second.start()
    second.wait_ready()
    try:
        assert second.registered == []
        assert "another program" in second.failed[TEST_COMBO]
    finally:
        second.stop()
        first.stop()


@windows_only
def test_the_listener_uses_register_hotkey_on_windows():
    # Not the shipped Ctrl+Alt+<n>: a running glance owns those, and the
    # point of RegisterHotKey is that a second owner is refused.
    from glance.config import HudConfig

    cfg = AppConfig(
        modes=[ModeConfig(name="summarize", hotkey="<ctrl>+<alt>+<shift>+q", system_prompt="s")],
        pause_hotkey="<ctrl>+<alt>+<shift>+w",
        hud=HudConfig(toggle_hotkey="<ctrl>+<alt>+<shift>+e",
                      clickthrough_hotkey="<ctrl>+<alt>+<shift>+r"),
    )
    listener = hk.HotkeyListener(cfg, lambda ev: None)
    assert listener.start() is True
    try:
        assert isinstance(listener._listener, hw.WinHotkeys)
        assert set(listener._listener.registered) == {
            "<ctrl>+<alt>+<shift>+q", "<ctrl>+<alt>+<shift>+w",
            "<ctrl>+<alt>+<shift>+e", "<ctrl>+<alt>+<shift>+r",
        }
    finally:
        listener.stop()
