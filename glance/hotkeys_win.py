"""Global hotkeys on Windows through RegisterHotKey, not a keyboard hook.

pynput implements global hotkeys on Windows with a low-level keyboard hook
(WH_KEYBOARD_LL): every keystroke on the system calls into Python, and
Windows *silently removes* the hook if one call takes longer than
LowLevelHooksTimeout. On a 2-core laptop with the model server holding most
of the RAM that happened in normal use: glance kept running, logged that all
six hotkeys were registered, and from then on never received a keypress
again - no error anywhere - until it was restarted.

RegisterHotKey hands the matching to Windows. Only the registered combos
are ever reported (as WM_HOTKEY on this thread's message queue), nothing is
called per keystroke, so there is nothing to time out. It also:

  * fails loudly when another program already owns a combo, instead of
    racing it;
  * takes MOD_NOREPEAT, so holding a key fires once (the hook fired on
    every modifier press while the digit was held, restarting captures);
  * matches AltGr as Ctrl+Alt with no special casing, because that is what
    Windows reports AltGr as.

Hotkeys are written in pynput syntax ('<ctrl>+<alt>+1') so config.yaml is
unchanged.
"""
from __future__ import annotations

import ctypes
import logging
import threading
from ctypes import wintypes as w
from typing import Callable

log = logging.getLogger("glance.hotkeys")

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
WM_HOTKEY, WM_QUIT = 0x0312, 0x0012
ERROR_HOTKEY_ALREADY_REGISTERED = 1409

MODIFIERS = {
    "ctrl": MOD_CONTROL, "ctrl_l": MOD_CONTROL, "ctrl_r": MOD_CONTROL,
    "alt": MOD_ALT, "alt_l": MOD_ALT, "alt_r": MOD_ALT, "alt_gr": MOD_CONTROL | MOD_ALT,
    "shift": MOD_SHIFT, "shift_l": MOD_SHIFT, "shift_r": MOD_SHIFT,
    "cmd": MOD_WIN, "cmd_l": MOD_WIN, "cmd_r": MOD_WIN,
}
NAMED_KEYS = {
    "space": 0x20, "enter": 0x0D, "tab": 0x09, "esc": 0x1B, "backspace": 0x08,
    "delete": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23,
    "page_up": 0x21, "page_down": 0x22, "up": 0x26, "down": 0x28,
    "left": 0x25, "right": 0x27, "print_screen": 0x2C, "pause": 0x13,
    **{f"f{n}": 0x6F + n for n in range(1, 25)},
}


def _user32():
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.RegisterHotKey.argtypes = [w.HWND, ctypes.c_int, w.UINT, w.UINT]
    u.RegisterHotKey.restype = w.BOOL
    u.UnregisterHotKey.argtypes = [w.HWND, ctypes.c_int]
    u.GetMessageW.argtypes = [ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT]
    u.GetMessageW.restype = w.BOOL
    u.PostThreadMessageW.argtypes = [w.DWORD, w.UINT, w.WPARAM, w.LPARAM]
    u.VkKeyScanW.argtypes = [w.WCHAR]
    u.VkKeyScanW.restype = ctypes.c_short
    return u


def parse(combo: str, vk_scan=None) -> tuple[int, int]:
    """'<ctrl>+<alt>+1' -> (MOD_CONTROL | MOD_ALT, 0x31).

    A single character goes through VkKeyScanW, so the virtual key is the one
    the current keyboard layout puts that character on ('.' is VK_OEM_PERIOD
    on US layouts and elsewhere on others).
    """
    mods, vk = 0, None
    for part in combo.split("+"):
        if part.startswith("<") and part.endswith(">"):
            name = part[1:-1].lower()
            if name in MODIFIERS:
                mods |= MODIFIERS[name]
            elif name in NAMED_KEYS:
                vk = NAMED_KEYS[name]
            else:
                raise ValueError(f"{combo!r}: unknown key <{name}>")
        elif len(part) == 1:
            if part.isalnum() and part.isascii():
                vk = ord(part.upper())  # VK codes for 0-9 and A-Z are their ASCII
            else:
                res = (vk_scan or _user32().VkKeyScanW)(part)
                if res == -1:
                    raise ValueError(f"{combo!r}: {part!r} is not on this keyboard layout")
                vk = res & 0xFF
                if res & 0x100:
                    mods |= MOD_SHIFT  # the character itself needs Shift
        else:
            raise ValueError(f"{combo!r}: cannot read {part!r}")
    if vk is None:
        raise ValueError(f"{combo!r}: no key besides modifiers")
    return mods, vk


class WinHotkeys(threading.Thread):
    """Registers combos on its own thread and calls back on WM_HOTKEY.

    RegisterHotKey binds a hotkey to the calling thread, so registration,
    the message loop and unregistration all happen in run().
    """

    def __init__(self, mapping: dict[str, Callable[[], None]]) -> None:
        super().__init__(name="glance-hotkeys", daemon=True)
        self._mapping = dict(mapping)
        self._tid: int | None = None
        self._ready = threading.Event()
        #: combo -> reason it could not be registered
        self.failed: dict[str, str] = {}
        self.registered: list[str] = []

    def run(self) -> None:
        u = _user32()
        self._tid = ctypes.WinDLL("kernel32").GetCurrentThreadId()
        callbacks: dict[int, Callable[[], None]] = {}
        for hk_id, (combo, cb) in enumerate(self._mapping.items(), start=1):
            try:
                mods, vk = parse(combo)
            except ValueError as e:
                self.failed[combo] = str(e)
                continue
            if u.RegisterHotKey(None, hk_id, mods | MOD_NOREPEAT, vk):
                callbacks[hk_id] = cb
                self.registered.append(combo)
            else:
                err = ctypes.get_last_error()
                self.failed[combo] = (
                    "another program already uses it"
                    if err == ERROR_HOTKEY_ALREADY_REGISTERED
                    else f"RegisterHotKey failed (error {err})"
                )
        self._ready.set()
        msg = w.MSG()
        try:
            while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    cb = callbacks.get(int(msg.wParam))
                    if cb is not None:
                        try:
                            cb()
                        except Exception as e:  # noqa: BLE001 - keep the loop alive
                            log.error("hotkey callback failed: %s: %s", type(e).__name__, e)
        finally:
            for hk_id in callbacks:
                u.UnregisterHotKey(None, hk_id)

    def wait_ready(self, timeout: float = 5.0) -> bool:
        return self._ready.wait(timeout)

    def stop(self) -> None:
        if self._tid is not None and self.is_alive():
            _user32().PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            self.join(timeout=2)
