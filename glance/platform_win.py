"""Windows specifics for the HUD and capture.

Run on Windows 11 23H2 (build 22631). Everything here is behind a platform
guard so it cannot affect macOS, and the HUD degrades to "visible in its own
captures" if any call fails.

Every Win32 call goes through private WinDLL instances, never the shared
ctypes.windll: setting argtypes on ctypes.windll.user32 would change them for
pynput and mss as well, which use that same object.

The asymmetry that shapes this module
-------------------------------------
macOS and Windows put capture exclusion on opposite sides of the relationship:

  macOS    the CAPTURER names windows to leave out
           SCContentFilter(display:excludingWindows:) - per capture, so the
           HUD is absent from glance's frames and present everywhere else.

  Windows  the WINDOW opts itself out of being captured
           SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE) - a property
           of the window, honoured by every capture path on the system.

That difference is not cosmetic and it is worth being explicit about: on
Windows there is no way to hide the panel from glance alone. Excluding it from
glance's captures also hides it from Zoom, Teams, OBS and any screenshot. The
alternative - hiding the window around each capture - flickers and races the
compositor, which is exactly what the macOS path was built to avoid.

WDA_EXCLUDEFROMCAPTURE needs Windows 10 version 2004 (build 19041) or newer.
On older builds the call succeeds with WDA_MONITOR instead, which blacks the
window out rather than removing it, so we check and report.
"""
from __future__ import annotations

import functools
import logging
import os
import platform
from pathlib import Path

log = logging.getLogger("glance.platform_win")

IS_WINDOWS = platform.system() == "Windows"

WDA_NONE = 0x00
WDA_MONITOR = 0x01
WDA_EXCLUDEFROMCAPTURE = 0x11  # Windows 10 2004+

#: SetWindowPos flags for "stay on top without stealing focus".
HWND_TOPMOST = -1
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010
SWP_NOZORDER = 0x0004
SWP_FRAMECHANGED = 0x0020

#: Extended window styles for click-through.
GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_LAYERED = 0x00080000


#: OpenProcess access right that works on other users' and elevated processes.
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259
#: DwmGetWindowAttribute: nonzero for windows that are "visible" but not
#: shown - suspended UWP apps, windows on another virtual desktop.
DWMWA_CLOAKED = 14


@functools.cache
def _user32():
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes as w  # noqa: PLC0415

    u = ctypes.WinDLL("user32", use_last_error=True)
    u.SetWindowDisplayAffinity.argtypes = [w.HWND, w.DWORD]
    u.SetWindowDisplayAffinity.restype = w.BOOL
    u.SetWindowPos.argtypes = [w.HWND, w.HWND, ctypes.c_int, ctypes.c_int,
                               ctypes.c_int, ctypes.c_int, w.UINT]
    u.SetWindowPos.restype = w.BOOL
    u.IsWindowVisible.argtypes = [w.HWND]
    u.IsIconic.argtypes = [w.HWND]
    u.GetWindowTextLengthW.argtypes = [w.HWND]
    u.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
    u.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
    u.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
    u.GetWindowThreadProcessId.restype = w.DWORD
    u.EnumWindows.argtypes = [_ENUM_PROC(), w.LPARAM]
    # LONG_PTR-sized on 64-bit; the non-Ptr variants would truncate it.
    u.GetWindowLongPtrW.argtypes = [w.HWND, ctypes.c_int]
    u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    u.SetWindowLongPtrW.argtypes = [w.HWND, ctypes.c_int, ctypes.c_ssize_t]
    u.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    return u


@functools.cache
def _ENUM_PROC():
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes as w  # noqa: PLC0415

    return ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)


@functools.cache
def _kernel32():
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes as w  # noqa: PLC0415

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    k.OpenProcess.restype = w.HANDLE
    k.CloseHandle.argtypes = [w.HANDLE]
    k.GetExitCodeProcess.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
    k.QueryFullProcessImageNameW.argtypes = [
        w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD),
    ]
    k.CreateEventW.argtypes = [ctypes.c_void_p, w.BOOL, w.BOOL, w.LPCWSTR]
    k.CreateEventW.restype = w.HANDLE
    k.OpenEventW.argtypes = [w.DWORD, w.BOOL, w.LPCWSTR]
    k.OpenEventW.restype = w.HANDLE
    k.SetEvent.argtypes = [w.HANDLE]
    k.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    k.WaitForSingleObject.restype = w.DWORD
    return k


def pid_alive(pid: int) -> bool:
    """Whether `pid` is a running process.

    Never use os.kill(pid, 0) for this on Windows. There is no signal 0
    there: os.kill with anything other than CTRL_C_EVENT / CTRL_BREAK_EVENT
    calls TerminateProcess, so the "is it alive?" probe kills the process.
    """
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes as w  # noqa: PLC0415

    k = _kernel32()
    h = k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return False
    try:
        code = w.DWORD()
        if not k.GetExitCodeProcess(h, ctypes.byref(code)):
            return False
        return code.value == STILL_ACTIVE
    finally:
        k.CloseHandle(h)


def process_image_path(pid: int) -> str | None:
    """Full path of the executable running as `pid`, or None."""
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes as w  # noqa: PLC0415

    k = _kernel32()
    h = k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return None
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = w.DWORD(len(buf))
        if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value
        return None
    finally:
        k.CloseHandle(h)


def _cloaked(hwnd: int) -> bool:
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes as w  # noqa: PLC0415

    try:
        val = w.DWORD()
        hr = ctypes.WinDLL("dwmapi").DwmGetWindowAttribute(
            w.HWND(hwnd), DWMWA_CLOAKED, ctypes.byref(val), ctypes.sizeof(val)
        )
        return hr == 0 and val.value != 0
    except OSError:
        return False


def list_windows():
    """On-screen top-level windows, in the same shape as platform_mac's.

    `owner` is the executable's stem ("1Password", "KeePassXC", "chrome"), so
    one denylist matches on both platforms. Unlike macOS a title is always
    readable on Windows - no permission gates it - so `title` is never None
    here and fail_closed_on_unknown_title never has to fire.

    Minimised and cloaked windows are left out: they are not in the frame.
    """
    if not IS_WINDOWS:
        return []
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes as w  # noqa: PLC0415

    from glance.platform_mac import WindowInfo  # noqa: PLC0415

    u = _user32()
    exe_stem: dict[int, str | None] = {}
    out = []

    def visit(hwnd, _lparam):
        # An exception escaping a WINFUNCTYPE callback is printed and
        # swallowed by ctypes, so catch here and keep enumerating.
        try:
            if not u.IsWindowVisible(hwnd) or u.IsIconic(hwnd) or _cloaked(hwnd):
                return True
            rect = w.RECT()
            if not u.GetWindowRect(hwnd, ctypes.byref(rect)):
                return True
            width, height = rect.right - rect.left, rect.bottom - rect.top
            if width <= 0 or height <= 0:
                return True
            n = u.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(hwnd, buf, n + 1)
            pid = w.DWORD()
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value not in exe_stem:
                path = process_image_path(pid.value)
                exe_stem[pid.value] = Path(path).stem if path else None
            out.append(WindowInfo(
                owner=exe_stem[pid.value],
                title=buf.value,
                bounds=(rect.left, rect.top, width, height),
                window_id=int(hwnd or 0),
            ))
        except Exception as e:  # noqa: BLE001
            log.debug("skipping a window: %s: %s", type(e).__name__, e)
        return True

    u.EnumWindows(_ENUM_PROC()(visit), 0)
    return out


#: Auto-reset event a second launch sets to ask the running glance to show
#: its panel - the Windows stand-in for SIGUSR1, which Windows does not have.
#: "Local\" scopes it to this login session, so another user's glance is
#: never poked.
REVEAL_EVENT = "Local\\glance-reveal"
EVENT_MODIFY_STATE = 0x0002
WAIT_OBJECT_0 = 0


def create_reveal_event() -> int | None:
    """Create the event the running instance polls. Keep the handle alive."""
    if not IS_WINDOWS:
        return None
    h = _kernel32().CreateEventW(None, False, False, REVEAL_EVENT)
    return int(h) if h else None


def reveal_requested(handle: int | None) -> bool:
    """Non-blocking; True once per request_reveal() from another launch."""
    if not handle:
        return False
    return _kernel32().WaitForSingleObject(handle, 0) == WAIT_OBJECT_0


def request_reveal() -> bool:
    """Ask the running instance to show its panel. False if none listens."""
    k = _kernel32()
    h = k.OpenEventW(EVENT_MODIFY_STATE, False, REVEAL_EVENT)
    if not h:
        return False
    try:
        return bool(k.SetEvent(h))
    finally:
        k.CloseHandle(h)


def runtime_dir() -> Path:
    """%LOCALAPPDATA%\\glance: per-user and not roamed between machines."""
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "glance"


def supports_exclude_from_capture() -> bool:
    """WDA_EXCLUDEFROMCAPTURE needs build 19041+."""
    if not IS_WINDOWS:
        return False
    try:
        build = int(platform.version().split(".")[-1])
    except (ValueError, IndexError):
        return False
    return build >= 19041


def exclude_from_capture(hwnd: int) -> bool:
    """Make this window invisible to every screen-capture path on the system.

    Returns True only if real exclusion was applied. On pre-2004 builds this
    returns False rather than silently falling back to WDA_MONITOR, which
    blacks the window out on screen instead of removing it from the capture -
    a visibly different and much worse outcome.
    """
    if not IS_WINDOWS:
        return False
    if not supports_exclude_from_capture():
        log.warning(
            "WDA_EXCLUDEFROMCAPTURE needs Windows 10 2004 (build 19041) or "
            "newer; the panel will appear in captures"
        )
        return False
    try:
        ok = bool(_user32().SetWindowDisplayAffinity(int(hwnd), WDA_EXCLUDEFROMCAPTURE))
        if not ok:
            import ctypes  # noqa: PLC0415

            log.warning(
                "SetWindowDisplayAffinity failed (GetLastError=%d)",
                ctypes.get_last_error(),
            )
        return ok
    except Exception as e:  # pragma: no cover - needs Windows
        log.warning("could not exclude the panel from capture: %s: %s",
                    type(e).__name__, e)
        return False


def set_click_through(hwnd: int, on: bool) -> bool:
    """Let mouse clicks pass through the window to whatever is underneath.

    WS_EX_TRANSPARENT on a layered window makes it invisible to hit-testing.
    It is set on the existing HWND rather than through Qt's
    WindowTransparentForInput flag, because changing a Qt window flag
    destroys and recreates the native window - and the new HWND would not
    have WDA_EXCLUDEFROMCAPTURE until it was re-applied, so the panel would
    flash into any screen share in between. WS_EX_LAYERED is only ever
    added: Qt's translucent background needs it.
    """
    if not IS_WINDOWS:
        return False
    u = _user32()
    style = u.GetWindowLongPtrW(int(hwnd), GWL_EXSTYLE)
    new = (style | WS_EX_TRANSPARENT | WS_EX_LAYERED) if on else (style & ~WS_EX_TRANSPARENT)
    if new != style:
        u.SetWindowLongPtrW(int(hwnd), GWL_EXSTYLE, new)
        u.SetWindowPos(int(hwnd), 0, 0, 0, 0, 0,
                       SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED)
    return bool(u.GetWindowLongPtrW(int(hwnd), GWL_EXSTYLE) & WS_EX_TRANSPARENT) == on


def set_topmost(hwnd: int) -> bool:
    """Keep the panel above other windows without taking focus.

    Windows has no equivalent of NSWindowCollectionBehaviorCanJoinAllSpaces:
    a window belongs to the virtual desktop it was created on, and pinning it
    across desktops needs the undocumented IVirtualDesktopManagerInternal COM
    interface, whose GUIDs change between Windows builds. Documented as a
    limitation rather than chased.
    """
    if not IS_WINDOWS:
        return False
    try:
        return bool(
            _user32().SetWindowPos(
                int(hwnd), HWND_TOPMOST, 0, 0, 0, 0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
            )
        )
    except Exception as e:  # pragma: no cover - needs Windows
        log.warning("could not pin the panel on top: %s: %s", type(e).__name__, e)
        return False
