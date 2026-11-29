# Notes — things that cost time

Every entry here is a real failure from building glance, with the symptom that
was actually visible, what turned out to be causing it, and how it was
confirmed. Most of them look like one thing and are another; several were only
reachable once an earlier one was fixed.

If you are extending glance, skim the headings. If you are debugging something
strange, the symptom you are seeing is probably one of these.

Everything up to [Windows](#windows) was measured on **macOS 27.2 (arm64),
Python 3.13**. The Windows section is marked separately because it is written
from the documented API and has never been run — it is kept apart rather than
blended in, so nothing there reads as verified when it is not.

---

## macOS permissions

### A grant follows the *running binary*, not the app you think you launched

Screen Recording, Accessibility and Input Monitoring are attached by TCC to
the code that is actually executing. Run glance from a terminal and the grant
belongs to Terminal or VS Code. Package it and the grant belongs to the
bundle — a separate identity that inherits nothing.

Verified by asking the same interpreter from both sides:

```
inside glance.app : screen_recording = False
under VS Code     : screen_recording = True
```

### Accessibility and Input Monitoring are two different grants

With only Accessibility, the hotkey listener starts cleanly, logs that it
registered every combo, and then **never receives a keystroke**. No error, no
warning, nothing in the log. `scripts/doctor.py` checks both for this reason;
`AXIsProcessTrusted()` answers the first, `IOHIDCheckAccess()` the second
(through ctypes — pyobjc has no IOKit binding).

### Querying a permission is not the same as asking for one

`CGPreflightScreenCaptureAccess()` and `AXIsProcessTrusted()` only report.
They do not prompt, and they do not put the app in the Privacy list — so
"enable glance under Accessibility" pointed at a row that did not exist, and
with `LSUIElement` set there is not even a Dock icon to drag in. The bundled
build now calls `CGRequestScreenCaptureAccess()` and
`AXIsProcessTrustedWithOptions({prompt: True})`, which raise the real dialogs
*and* register the app. Running from a terminal it still only warns, because
that grant would attach to the terminal.

### macOS re-reads grants at launch

Granting something to a running app changes nothing until it restarts. Quit
from the menu bar and start it again.

### Ad-hoc signing ties the identity to the bundle's hash

`codesign -s -` is free and needs no Apple account, but the identity is the
cdhash. Rebuild the bundle and macOS may ask for the grants again. Editing the
*source* is fine — the bundle points at the project — so only
`scripts/build_app.py` runs disturb it.

---

## Packaging

### `exec` replaces the process image, so a wrapper script defeats the bundle

The first launcher did `exec /path/to/.venv/bin/python main.py`. That looks
reasonable and cannot work: after `exec`, the running binary was
`/Library/Frameworks/Python.framework/.../python3.13`, outside `glance.app`
entirely. Screen Recording could be granted to glance.app any number of times
and nothing changed, through both LaunchServices and launchd.

### `bin/python3.13` is itself a stub — and `sys.executable` will lie to you

Copying the interpreter into the bundle does not fix it. On a framework build
that binary immediately re-execs `Python.app/Contents/MacOS/Python`. Measured
with `proc_pidpath`, before Qt was even imported:

```
real running image : /Library/Frameworks/.../Python.app/.../Python
sys.executable     : /…/glance.app/Contents/MacOS/python     <- not the truth
```

`sys.executable` is preserved across that re-exec, so a check written against
it reports success while the process is somewhere else. The crash report
agreed: `codeSigningID = org.python.python`.

**If you need to know what is really running, use `proc_pidpath`, not
`sys.executable`.**

### Copying `Python.app`'s own binary is killed outright

Exit 137 — SIGKILL — because its signature does not survive being moved out of
the framework.

### What works: embed CPython in a small compiled launcher

`scripts/launcher.c` calls `Py_BytesMain`. Nothing re-execs, the running image
is the launcher itself, and the launcher is signed as part of the bundle. ~34
KB, and the bundle stays thin — it points at the project's `.venv` rather than
vendoring anything.

### A symlink out of the bundle invalidates the signature

Linking `Contents/lib` at the project's `.venv/lib` works at runtime and fails
`codesign --verify --deep --strict` with *"invalid destination for symbolic
link in bundle"*. An invalid signature means no stable identity, which defeats
the entire exercise. `site-packages` is supplied through `PYTHONPATH` instead.

### launchd starts agents with `/` as the working directory

So a relative `config.yaml` resolves to `/config.yaml` and the app exits with
"no config". Running from a terminal never hits this, because you happen to be
in the project directory.

### stdout is block-buffered when it is a file

The session URL never reached `~/Library/Logs/glance.log`, so a packaged user
could not open the web view at all — the URL carries the token. Invisible from
a terminal, fatal when installed. `banner()` flushes; the launcher also sets
`PYTHONUNBUFFERED`.

### launchd and LaunchServices export different things

LaunchServices sets `__CFBundleIdentifier`; launchd does not. Detecting
"am I bundled?" from that alone silently gave a bundled app the terminal's
permission instructions. The launcher exports `GLANCE_BUNDLE_ID` itself.

---

## The floating panel

### Floating over fullscreen is an *application* property, not a window level

This is the one that looks most like a window-level problem and is not. At
`NSStatusWindowLevel` (25), 101 and 1000 the panel behaved identically:
visible windowed, invisible over another app's fullscreen Space. A window's
Space membership follows the app's **activation policy**.

```
policy = regular    windowed True   fullscreen False
policy = accessory  windowed True   fullscreen True
```

`NSApplicationActivationPolicyAccessory`, set *before* the window is created.
With it, all three levels work — so the level stays at the polite 25 rather
than covering system alerts.

### `Qt::Tool` is an `NSPanel`, and an NSPanel hides when the app deactivates

Reported as "it overlays some apps until I close them and reopen". The panel
existed at layer 25, at the right position, with `onscreen=None`. Not behind
anything — gone. glance is an accessory app, so it is inactive nearly always.

`setHidesOnDeactivate_(False)` fixes it, but **Qt re-applies its own value**,
so setting it once at startup does not hold.

### Qt resets window properties it owns, so assert them on a timer

Level, collection behaviour, `hidesOnDeactivate` and `sharingType` are all
re-applied every two seconds (`hud.keep_on_top_s`). `orderFrontRegardless()`
raises the window *without activating the app*, so the panel never steals
focus from whatever is being typed into.

### Do not gate a watchdog on `isVisible()`

Qt reports a window as not visible once AppKit has hidden it — which is
exactly the condition the watchdog exists to repair. It stood down at the only
moment it mattered. Track your own intent instead.

### A frameless window can be dragged off screen and lost

Found at `y = -58`: above the menu bar, unreachable, and with `LSUIElement`
there is no Dock icon to recover from. Dragging is clamped, and there is a
"Reset position" menu item as a second way back.

### `objc.objc_object()` on a bad handle segfaults rather than raising

`winId()` is 0 before a window is realised, and Qt's `offscreen`/`minimal`
platforms have no NSWindow at all. Check `QApplication.platformName()` and the
handle first — otherwise any headless run dies instantly.

---

## Hotkeys

### pynput ignores injected events, so hotkeys cannot be auto-tested

`GlobalHotKeys._on_press(self, key, injected)` skips injected events by
design, so a `keyboard.Controller()` press can never fire a real hotkey. The
tap receives them — a plain `Listener` sees all ten events — but the hotkey
never matches. **A physical keypress is the only way to test this.**

### pynput calls Carbon Text Services on its own thread

Which is fine until an AppKit run loop exists. With the HUD up, HIToolbox
asserts those calls are main-queue only and SIGTRAPs the process:

```
dispatch_assert_queue_fail
HIToolbox  TSMGetInputSourceProperty
thread_run                       <- not the main thread
```

So glance aborted on launch whenever `--hud` and hotkeys were both on — which
is the default for the packaged app, and a combination that had never been
tested together because every HUD test passed `--no-hotkeys`.

The context is plain data — `(keyboard_type, layout_data)`, an int and a bytes
— so `hotkeys.prime_keycode_context()` builds it on the main thread and hands
the listener a cached copy. Trade-off: changing keyboard layout needs a
restart.

### pynput does not consume the keystroke

`suppress` defaults off, so the focused application also receives ⌘⇧2. A web
page watching for unusual modifier combinations can see it.

### On Windows the hook dies silently; use RegisterHotKey

pynput's Windows listener is a low-level keyboard hook (`WH_KEYBOARD_LL`):
every keystroke on the system calls into Python, and if one call runs past
`LowLevelHooksTimeout` Windows removes the hook without telling anyone. On
a 2-core laptop with the model server holding most of the RAM this
happened in ordinary use: glance logged all six hotkeys as registered,
stayed up, answered its web view - and never saw another keypress until it
was restarted. The first Windows fix (folding AltGr into Alt) was real but
treated a symptom of the same backend.

Windows now uses `RegisterHotKey` (`glance/hotkeys_win.py`): Windows does
the matching and posts `WM_HOTKEY` for the registered combos only, so
nothing runs per keystroke and nothing can time out. `MOD_NOREPEAT` stops
the double-fire a held key caused, AltGr arrives as Ctrl+Alt with no
special case, and a combo another program owns fails at registration with
its name in the log instead of quietly never firing. Unlike the hook it
also answers injected input, so `tests/test_hotkeys.py` presses real
chords through `keybd_event` - the first hotkey test here that does not
need a human. And unlike the hook it consumes the keystroke: the focused
application (or web page) no longer receives Ctrl+Alt+<n> at all.

### Some chords never leave the keyboard

On the Lenovo V14 test laptop Ctrl+Alt+2 never fired while Ctrl+Alt+1, 3
and 4 did - and an injected Ctrl+Alt+2 worked. A raw key monitor settled
it: with the left Ctrl held, pressing 2 produced *no event at all*; 2 alone
and Alt+2 arrived. The keyboard matrix cannot report that chord (key
jamming), so nothing in Windows, and nothing glance does, can see it.

What makes this findable rather than a mystery: the orchestrator logs
`hotkey <mode> pressed` the moment a press arrives (it used to log only
after the capture, so a press cancelled by a quicker second one left no
trace either), and an injected press tells software from keyboard. The fix
is a different chord in config.yaml; test candidates by registering them
with `WinHotkeys` and pressing each - Ctrl+Alt+5 and Ctrl+Alt+Q fired on
that keyboard, Ctrl+Alt+S did not.

---

## Model and conversation

### History must be what was actually sent

The orchestrator recorded the user turn as `"[solve] describe the current
screen"` while the processor really sent the mode's `user_prompt`. A follow-up
then saw a transcript where the assistant answered a question nobody had
asked, and an 8B model loses the thread completely — it replied with nothing
at all. `DEFAULT_USER_PROMPT` now lives in one place.

### The user turn steers the answer more than the system prompt does

A mode told to answer still described the screen, because the user turn said
*"Here is the current screen capture."* — an invitation to describe. Modes set
their own `user_prompt` for this reason.

### Never record an empty reply

A blank panel looks like a hang, and recording the empty turn teaches the
model, through its own transcript, that saying nothing is acceptable here.

### Keep the image where it was first sent, or every follow-up re-reads it

A follow-up was built as `[history as text] -> [follow-up + image]`. The
image moved from the capture's turn to the newest question, so the prompt
never started the way the previous one had, and a local server re-processed
the whole screenshot every time. On a CPU-only laptop that made a follow-up
as slow as the capture itself: 2 min 29 s to answer "what is the error
rate?". Now each Exchange records the `frame_ts` it was asked about and the
image stays on that turn; a follow-up's prompt is byte-identical to the
previous prompt plus its answer, llama-server reuses its KV cache, and the
same follow-up took 2.5 s (16 new tokens processed). Cloud APIs with prompt
caching benefit the same way. The JPEG has to be re-encoded identically for
this to hold, which it is: same image, same quality.

---

## Process lifecycle

### A PID alone is not identity

The pidfile outlives an unclean shutdown and PIDs are reused, so after a
reboot the recorded number often belongs to something else. Trusting it meant
glance decided it was already running and exited — nothing started at login —
and sent `SIGUSR1` to whatever held that PID, whose default disposition is to
**terminate** it. A stale pidfile could kill an unrelated process.

The executable path is now recorded beside the PID and verified:

```
INFO glance.singleton pidfile points at /bin/sleep, not glance; treating it as stale
```

### Qt's run loop does not service Python signal handlers

So `SIGTERM` was ignored — `launchctl bootout` and `pkill` did nothing, stale
instances survived holding the port, and the *next* instance then failed to
bind. One bug manufacturing another. A low-frequency `QTimer` gives the
interpreter a chance to run the handler.

### A failed server must not leave a live window behind

uvicorn could not bind, which killed the asyncio side, while Qt kept the
process alive. The panel sat there looking healthy with no server behind it,
and every WebSocket connection got a bare 403 with nothing in the log.

### Ollama ships no LaunchAgent

Its server is a child of Ollama.app, started by hand. So glance came back
after a reboot and failed every capture. `scripts/launch_agent.py --service
ollama` runs it headlessly — and **stands down if something is already
listening**, because two servers race for 11434 and the loser exits with
`address already in use`, respawning into the same failure under KeepAlive.

---

## What a page can and cannot see

`testsite/` is a detector that tries every signal a browser actually has:
focus/blur, `hasFocus`, Page Visibility, pointer leave, window and screen
geometry, `devicePixelRatio`, frame-timing jitter, long tasks,
`elementFromPoint`, keystroke observation and `getDisplayMedia`.

With the panel measurably over the page (560×298 px of overlap) and a capture
running: **0 of 10 signals fired.**

That is not stealth engineering. It is the browser sandbox — a page is told
about its own DOM and its own input, never about other windows. Raycast,
1Password and a screen reader would all score the same zero.

**Two things do see the panel**, and both are documented in the page itself:

- a screen share, if the user grants it
- the hotkeys, which pynput does not consume

And none of it applies to native software. Anything installed to inspect the
machine finds glance immediately, with no permissions at all:

```
layer=25 alpha=0.28 glance 560x298    <- CGWindowListCopyWindowInfo
/Users/…/glance.app/Contents/MacOS/glance   <- plain ps
glance 127.0.0.1:8765                 <- lsof
dist/glance.app, com.glance.app.plist <- on disk
```

`hud.hide_from_screen_recording` (`NSWindowSharingNone`, the mechanism
1Password uses) removes the window's **pixels** from other software's
captures. Measured: an ordinary capture and one that explicitly excludes the
panel differ by **0.00** over the panel's rect. It does not hide glance from
any of the four signals above. It is a privacy feature for your own
recordings, not concealment.

---

## Windows

> Everything above was measured on macOS 27.2 (arm64). This section was first
> written against the documented Win32 API alone; it has since been run on
> Windows 11 23H2 (build 22631, x64, a 2-core Ryzen 3 with 6 GB RAM and
> integrated graphics). The first subsection is what that run found.

### What the first Windows run found

- **`os.kill(pid, 0)` kills the process.** On POSIX it is the standard
  "does this PID exist?" probe. On Windows there is no signal 0: `os.kill`
  with anything but `CTRL_C_EVENT`/`CTRL_BREAK_EVENT` calls
  `TerminateProcess(handle, sig)`. `singleton.live_pid()` used it on the PID
  in the pidfile - which after a reboot can belong to any program - so a
  stale pidfile meant glance would kill an unrelated process at startup.
  Two tests pointed it at the test runner's own parent process. Liveness now comes from
  `OpenProcess` + `GetExitCodeProcess`, and a test fails if `os.kill` is
  reached on Windows at all.
- **No SIGUSR1.** `signal.SIGUSR1` does not exist, so `--hud` raised
  `AttributeError` before the panel appeared. The second-launch poke is now
  an auto-reset named event, `Local\glance-reveal`, checked by the existing
  1 s wake timer - no extra thread, and `Local\` keeps it per-session.
- **The denylist was silently off.** `list_windows()` returned `[]` off
  macOS, so `PrivacyGuard` allowed every capture with a password manager on
  screen. It now uses `EnumWindows`, skipping minimised and DWM-cloaked
  windows (suspended UWP apps, other virtual desktops). Titles are always
  readable on Windows, so fail-closed never has to fire.
- **Mac hotkeys are shell-reserved.** pynput's `<cmd>` is the Windows key,
  and Win+Shift+1..9 launches the nth taskbar app, Win+. opens the emoji
  panel - Windows consumes them before pynput sees anything. The config
  loader reads `<cmd>+<shift>` as `<ctrl>+<alt>`, so one example config
  serves both platforms.
- **Never set argtypes on `ctypes.windll.user32`.** It is one shared object;
  mss and pynput call through it too. `platform_win` uses private
  `WinDLL(..., use_last_error=True)` instances, which is also what makes
  `ctypes.get_last_error()` return anything other than 0.
- **The venv's `python.exe` is a launcher stub** living inside the checkout:
  it starts the real interpreter as a child. So the parent of any glance
  process has "glance" in its path, which broke a test that assumed the
  parent shell could never look like glance. (`sys.executable` reports the
  stub; `QueryFullProcessImageNameW` on our own PID reports the base
  interpreter.)
- **`read_text()` without an encoding is cp1252 on Windows.** Config is now
  read as UTF-8 explicitly.

### Most of the macOS pain simply does not exist here

- **No permission system for screen capture or input.** There is no TCC
  equivalent, so there is nothing to grant, nothing to re-grant, and no
  identity for a grant to attach to. The entire "permissions" and most of the
  "packaging" sections above are macOS-only problems.
- **No framework-Python re-exec.** `python.exe` is not a stub that re-execs
  into an app bundle, so the saga that produced `scripts/launcher.c` has no
  Windows counterpart. PyInstaller is the ordinary route to an `.exe`.
- **No Spaces, so no activation-policy trap.** The thing that took longest to
  diagnose on macOS — floating over fullscreen being an *application*
  property — has no Windows equivalent.
- **`Qt::Tool` is not an `NSPanel`.** The hide-on-deactivate behaviour that
  made the panel vanish is specific to AppKit.

### The one real asymmetry: who does the excluding

|  | macOS | Windows |
|---|---|---|
| Who excludes | the **capturer**, per capture | the **window itself**, once |
| API | `SCContentFilter(display:excludingWindows:)` | `SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)` |
| Scope | glance's own frames only | **every** capture on the system |

This is not a setting, it is the shape of the API. On macOS the panel is
absent from glance's frames and visible to Zoom and OBS unless you opt in with
`hud.hide_from_screen_recording`. On Windows there is no per-capture
exclusion: keeping the panel out of glance's own captures necessarily keeps it
out of screen sharing and screenshots too.

`WDA_EXCLUDEFROMCAPTURE` needs **Windows 10 2004 (build 19041)** or newer.
glance refuses to fall back to `WDA_MONITOR` on older builds, because that
blacks the window out *on screen* rather than removing it from the capture —
visibly worse than doing nothing. It logs and leaves the panel visible
instead.

### Known gaps, not yet solved

- **Virtual desktops.** There is no `NSWindowCollectionBehaviorCanJoinAllSpaces`
  equivalent. A window belongs to the desktop it was created on. Pinning
  across desktops needs the undocumented `IVirtualDesktopManagerInternal` COM
  interface, whose GUIDs change between Windows builds — deliberately not
  chased.
- **Autostart** is a `shell:startup` shortcut, which `install.cmd -Startup`
  creates (pointing at `pythonw.exe`, so no console window).
  `scripts/launch_agent.py` is macOS-only.
- **Capture backend.** mss (GDI `BitBlt`) is what runs and is verified, and
  it honours `WDA_EXCLUDEFROMCAPTURE`. `dxcam` (DXGI Desktop Duplication) is
  still only an optional extra with no source behind it.
- **Code signing.** An unsigned `.exe` triggers SmartScreen. An OV certificate
  earns reputation slowly; an EV one is immediate and costs roughly $300/yr.
  As on macOS, building from source avoids the question entirely.

### What to check first, in this order

Each step depends on the one before it, which is the lesson from the macOS
side — several bugs there were only reachable once an earlier one was fixed.
Status from the first Windows 11 run in brackets.

1. `scripts/doctor.py` runs and the imports resolve. **[done]**
2. Headless path: `--source file:assets/sample.png --processor mock`. **[done]**
3. Real capture: `--source screen --processor mock`. **[done, through the
   privacy guard and a live WebSocket]**
4. Hotkeys fire **by physical keypress** — synthetic ones cannot test this
   (see above), and the HUD-plus-hotkeys combination is exactly what aborted
   on macOS, so test them together rather than separately. **[listener
   registers all six combos with --hud and stays up; keypress needs a
   human]**
5. Panel floats and stays on top; check it survives another app launching.
   **[WS_EX_TOPMOST set; re-asserted by the keep-on-top timer]**
6. `SetWindowDisplayAffinity` returns true **and** the panel is still visible
   on screen afterwards — verify both, since the failure mode of the older
   flag is a window that blanks itself. **[GetWindowDisplayAffinity reads
   back 0x11]**
7. Record the screen and confirm the panel is absent from the file. **[inside
   its rect, mss with the panel up vs. after it is gone differs by 0.0]**

### Smaller things that will differ

- `.venv\Scripts\python.exe`, not `.venv/bin/python`.
- Ollama on Windows runs as a background application; it has no LaunchAgent to
  install, so the `--service ollama` command does not apply.
- `127.0.0.1` binding and the token scheme are unchanged — the server is
  platform-neutral.

---

## Testing habits that paid off

- **Measure, do not eyeball.** "The panel is excluded" became *inside its rect,
  plain-vs-excluded differs by 58.8 while plain-vs-plain is 0.00; outside,
  both are 1.0.*
- **Test the combination, not just the parts.** HUD and hotkeys each worked;
  together they aborted on launch. Every HUD test had passed `--no-hotkeys`.
- **Install it.** The working-directory bug, the buffered session URL, the
  permission text and the TCC identity were all invisible from a terminal.
- **Distrust the convenient check.** `sys.executable` said the fix had worked
  while the process was running from somewhere else entirely.
