# Installing glance

glance reads your screen on a hotkey, sends the frame to a vision model, and
streams the answer back to a floating panel and a local web page.

It runs on **macOS** (developed on macOS 27.2, arm64) and **Windows 10 2004+
/ 11** (run on Windows 11 23H2, x64), Python 3.13. Each platform has a
one-command installer: [macOS](#macos) `./install.sh`, [Windows](#windows)
`install.cmd`.

If something behaves strangely rather than simply failing, check
[NOTES.md](NOTES.md) first: it collects the failures that cost real time,
and several of them present as something other than what they are.

---

## What it needs

glance itself is negligible — **60 MB** resident and a few hundred KB of
Python. Essentially all of the requirement is the model you point it at.

### If you run the model locally (the default)

Measured on a MacBook Pro M1 Pro, 16 GB, running `qwen3-vl:8b`:

| | |
|---|---|
| Model on disk | **6.2 GB** (8.2B params, Q4_K_M) |
| Peak RAM while answering | **6.1 GB** |
| glance's own RSS | 0.06 GB |
| One capture → full answer | **~60 s** |

The first capture after a cold start is slower, because the model has to be
read into memory before any tokens appear.

You do not have to work this out by hand. The installers run
`scripts/pick_model.py`, which reads RAM, GPU and core count, writes the
right model into `config.yaml` and pulls it. Run it yourself any time:

```bash
python scripts/pick_model.py                 # what it would pick, and why
python scripts/pick_model.py --apply --pull  # set it and download it
```

What it chooses (RAM after ~3.5–4 GB for the OS, or VRAM on an NVIDIA GPU):

| Machine | Model | On disk |
|---|---|---|
| ~6 GB RAM, CPU only | `qwen3-vl:2b` | 1.9 GB |
| 8 GB | `qwen3-vl:4b` | 3.3 GB |
| 16 GB, or Apple Silicon 16 GB | `qwen3-vl:8b` — what the prompts are tuned on | 6.1 GB |
| 32 GB+ | `qwen3-vl:30b` | 19 GB |
| NVIDIA GPU | the largest that fits in **VRAM** | |

On a CPU with 4 or fewer cores it also downsizes frames to 1024 px and
raises the timeout, because a capture takes minutes rather than seconds there.

**It must be a vision model.** `llama3.1:8b`, `llama3.2` and `deepseek-r1:8b`
cannot see images at all; they will fail or hallucinate. Vision-capable options include
`qwen3-vl` (any size), `llava`, `llama3.2-vision` and `minicpm-v`.

On Apple Silicon the GPU is used through Metal automatically and shares system
memory, so the RAM figure above is the whole story. On a PC with a discrete
GPU, the model wants that much **VRAM** to run on the GPU; with less it falls
back to CPU and gets much slower.

### If you use a cloud model instead

Point `provider.base_url` at a hosted endpoint and the local requirement
disappears — nothing but glance runs on your machine. The trade is absolute:
**every captured frame leaves your machine** and goes to that vendor, and you
pay per image. The local default exists so neither of those is true.

### Everything else

- **macOS 14+** for ScreenCaptureKit and the `--hud` panel. The portable
  `--source screen` path works on older macOS.
- **Python 3.11–3.14**, a framework build (python.org or `uv python install`);
  `scripts/build_app.py` needs its `python-config` to build the launcher.
- **Xcode Command Line Tools** (`xcode-select --install`) — only to build the
  app bundle, not to run from source.
- **Disk**: ~1.2 GB for the virtualenv (PyQt6 and onnxruntime dominate), plus
  the model.

## macOS

### 1. From source (recommended first run)

```bash
git clone https://github.com/Kambot12/glance && cd glance
./install.sh                        # uv, deps, Ollama, the right model, doctor
```

or by hand:

```bash
uv sync --extra hud --extra sck     # add --extra ocr for on-image text
.venv/bin/python scripts/pick_model.py --apply --pull
.venv/bin/python scripts/doctor.py  # tells you exactly what is missing
```

Run the headless path first. It needs no permissions, no model and no API key,
so it isolates "is the install good?" from "are the permissions good?":

```bash
.venv/bin/python main.py --source file:assets/sample.png --processor mock --no-hotkeys
```

Then the real thing:

```bash
.venv/bin/python main.py --hud --processor openai
```

Run this way, macOS attributes Screen Recording to **your terminal**, not to
glance. That is fine for development and is why step 2 exists.

### 2. Install as an app

```bash
.venv/bin/python scripts/build_app.py
open dist/glance.app
```

This builds a real `glance.app`, so permissions belong to glance instead of to
whichever terminal happened to launch it. The bundle is thin — it points at the
project's `.venv` rather than vendoring Python, so the build is instant and you
can always see what it runs (`dist/glance.app/Contents/MacOS/glance`).

**Building locally is deliberate.** Gatekeeper quarantines files that were
*downloaded*; an app you built yourself is never quarantined, so this path
needs no Apple Developer account, no `$99/yr`, no notarization, and shows no
"damaged / unidentified developer" dialog. See
[Distributing builds](#distributing-builds) for when that changes.

### 3. Start it at login

```bash
.venv/bin/python scripts/launch_agent.py install     # --keep-alive to restart on exit
.venv/bin/python scripts/launch_agent.py status
.venv/bin/python scripts/launch_agent.py uninstall
```

Logs go to `~/Library/Logs/glance.log`.

### 3b. Start the model endpoint at login too

glance is only useful with a model behind it, and Ollama does **not** install
a LaunchAgent of its own — it is started by Ollama.app, by hand. Without this
step glance comes back after a reboot and every capture fails at the model
step.

```bash
.venv/bin/python scripts/launch_agent.py install --service ollama
.venv/bin/python scripts/launch_agent.py status  --service ollama
.venv/bin/python scripts/launch_agent.py uninstall --service ollama
```

That serves the model headlessly, so Ollama.app never has to be open. Logs go
to `~/Library/Logs/ollama-serve.log`.

The agent stands down if something is already listening on 11434, so it can
coexist with Ollama.app in either order. Without that guard the two race for
the port and the loser exits with `address already in use` — and with
`--keep-alive` it would respawn straight back into the same failure.

### 4. Grant permissions

A bundle has its **own** identity. A grant you gave Terminal, iTerm or VS Code
does **not** carry over to `glance.app` — this is the single most common
reason a fresh install appears to do nothing.

| Permission | Needed for | Where |
|---|---|---|
| Screen & System Audio Recording | every screen capture | System Settings → Privacy & Security |
| Accessibility | global hotkeys | System Settings → Privacy & Security |
| Input Monitoring | global hotkeys | System Settings → Privacy & Security |

Accessibility and Input Monitoring are **separate grants**. With only
Accessibility, the hotkey listener starts cleanly and then never receives a
keystroke — `scripts/doctor.py` checks both for exactly this reason.

macOS only re-reads a grant at launch, so **quit glance from the menu bar and
start it again** after changing anything.

### Hotkeys

| Hotkey | Does |
|---|---|
| **⌘⇧1** | summarize what is on screen |
| **⌘⇧2** | **solve** — answers the question on screen, answer only |
| **⌘⇧3** | explain the code on screen |
| **⌘⇧4** | read a dashboard or chart |
| **⌘⇧0** | pause / resume |
| **⌘⇧.** | show / hide the panel |
| **⌘⇧,** | click-through on / off |

All of them are `config.yaml`; the modes are just a name, a hotkey and a
system prompt, so adding your own is three lines.

### The panel and screen recording

By default the panel is kept out of screen recordings and screen shares
(`hud.hide_from_screen_recording`). On macOS that is `NSWindowSharingNone`,
the same mechanism 1Password uses to keep a vault out of a recording; on
Windows `SetWindowDisplayAffinity` does it and cannot do otherwise.

Be clear about what that is and is not. It removes the window's **pixels**
from captures made by other software. It does **not** hide glance from:

- the window list — `CGWindowListCopyWindowInfo` still enumerates it, with no
  permissions required
- the process list — plain `ps` shows `glance.app/Contents/MacOS/glance`
- the port it listens on — `127.0.0.1:8765`
- the files on disk — `glance.app` and its LaunchAgent plist

So it is a privacy feature for your own recordings, not concealment. Any
software installed specifically to inspect the machine finds glance
immediately, by any of the four signals above.

### The panel

Hiding the panel never cancels anything. A capture already in flight runs to
completion, and if it finishes while the panel is down the answer is kept and
the status reads **answer ready**; the next time you bring the panel up it is
shown at full opacity rather than fading straight back.

A finished answer also stays readable for `hud.hold_after_answer_s` seconds
(8 by default) before fading, so a response does not drop to 28% the instant
it lands.

It rests at **28% opacity** so it does not sit in front of what you are
reading, and goes solid when you point at it or while an answer is streaming
in. Both values are `hud.opacity` and `hud.opacity_active`.

### Quitting and the menu bar

A bundled glance runs as an agent: no Dock icon. The menu-bar item is the only
affordance — Show/Hide the panel, trigger a mode, **Reset position**, Quit.
Right-clicking the panel gives the same menu.

---

## Windows

Needs **Windows 10 version 2004 (build 19041) or newer**, or Windows 11.
Nothing else - no git, no Python: the installer fetches uv, which fetches
its own Python.

### 1. Install

```powershell
powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/Kambot12/glance/main/scripts/install.ps1 | iex"
```

That downloads glance to `%LOCALAPPDATA%\Programs\glance`. From a download
or clone, double-click `install.cmd` instead; it installs in place. Either
way it does, in order:

1. installs **uv** (with `winget`, or from uv's own checksummed release if
   winget is missing or fails)
2. `uv sync --extra hud` - Python 3.13, the pinned dependencies, the panel
3. checks the PC - CPU, RAM, and the graphics card from the registry
   (discrete NVIDIA / Radeon RX / Arc cards by their own memory; integrated
   graphics by the RAM reserved for them) - recommends a size with the
   reasons, lists every size, and asks. Enter takes the recommendation; a
   typo asks again; a size too big for the PC asks for confirmation first
4. `scripts/model.py install <size>`: downloads llama.cpp (the Vulkan build
   if any GPU is visible, integrated graphics included, else the CPU build)
   and the Qwen3-VL model, all resumable and checked against published
   SHA-256s; generates the server's API key; points `config.yaml` and `.env`
   at it; starts the server and waits until it answers
5. adds **glance** to the Start menu, the desktop and sign-in
6. starts glance

Every step checks before it acts, so re-running it is how you resume or
repair. Options: `-Model 4b` skips the question, `-Cpu` never uses the GPU,
`-NoStartup` leaves sign-in alone, `-Yes` takes the recommended answers.
`install.cmd -Uninstall` removes the shortcuts, stops the server and offers
to delete the downloads.

### 2. Run

```powershell
.\glance.cmd                 # panel + hotkeys + local model
```

It prints a `http://127.0.0.1:8765/#t=...` link for the web view, and puts an
eye icon in the system tray (Show/Hide, modes, Quit).

| Hotkey | Does |
|---|---|
| **Ctrl+Alt+1** | summarize what is on screen |
| **Ctrl+Alt+2** | **solve** - answers the question on screen |
| **Ctrl+Alt+3** | explain the code on screen |
| **Ctrl+Alt+4** | read a dashboard or chart |
| **Ctrl+Alt+0** | pause / resume |
| **Ctrl+Alt+.** | show / hide the panel |
| **Ctrl+Alt+,** | click-through on / off |

These are the same `config.yaml` entries as on a Mac. The file writes them
Mac-style (`<cmd>+<shift>+1`) and glance reads `<cmd>+<shift>` as
`<ctrl>+<alt>` on Windows, because Win+Shift+<n> is taken by the taskbar.
A hotkey written without `<cmd>` is used exactly as written. On keyboard
layouts where Ctrl+Alt is AltGr (German, Polish, ...) pick another
combination, e.g. `<ctrl>+<shift>+1`.

### 3. Sign-in

The installer puts a `glance` shortcut in `shell:startup` (skip it with
`-NoStartup`). It runs `pythonw.exe`, so no console window opens; with no
console, glance writes what it would have printed to
`%LOCALAPPDATA%\glance\glance.log`. glance starts the model server itself,
so that one shortcut brings everything up. Turn it off in Task Manager ->
Startup apps.

### How Windows differs

- **No permissions.** There is no Screen Recording, Accessibility or Input
  Monitoring to grant; the whole macOS permission story disappears.
- **The panel hides itself from *every* capture, not just glance's.**

| | macOS | Windows |
|---|---|---|
| Who excludes | the **capturer** | the **window itself** |
| API | `SCContentFilter(display:excludingWindows:)` | `SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)` |
| Scope | per capture - hidden from glance only | system-wide - hidden from **everything** |

  On macOS the panel is removed from glance's frames and stays visible to
  Zoom, Teams and OBS. On Windows there is no per-capture exclusion: keeping
  it out of glance's captures also keeps it out of screen shares and
  screenshots. On builds before 19041 glance logs a warning and leaves the
  panel visible rather than use `WDA_MONITOR`, which blacks it out on screen.
- **The denylist matches the `.exe` name** (`1Password`, `Bitwarden`,
  `KeePass`, ...) and window titles, which are always readable on Windows.
- **Virtual desktops.** The panel belongs to the desktop it was created on;
  pinning across desktops needs an undocumented COM interface whose GUIDs
  change between builds, so it is not attempted.
- **Weak laptops.** On a CPU-only machine with 2-4 cores, even `qwen3-vl:2b`
  takes minutes per capture. `pick_model.py` sets a 15-minute timeout and
  1024 px frames for that case. Close browser tabs before a capture; the
  model needs the RAM.

## Without Ollama: llama.cpp's `llama-server`

glance talks to any OpenAI-compatible `/v1` endpoint, and `llama-server` is
one. It is worth it on a slow connection or a CPU-only PC: Ollama's Windows
installer is ~2 GB, most of it GPU libraries such a machine never loads,
while llama.cpp's CPU build is ~25 MB. The model is the same Qwen3-VL at
the same quantization, so the answers are the same.

1. From <https://github.com/ggml-org/llama.cpp/releases> take
   `llama-<build>-bin-win-vulkan-x64.zip` if the PC has *any* GPU,
   integrated AMD/Intel graphics included, otherwise
   `llama-<build>-bin-win-cpu-x64.zip` (macOS: `brew install llama.cpp`,
   which uses Metal). Unzip it. `llama-server --list-devices` shows what
   the Vulkan build can use.
2. From <https://huggingface.co/Qwen/Qwen3-VL-2B-Instruct-GGUF> take the
   model and its vision projector (use the `4B` / `8B` repos for bigger
   machines):
   - `Qwen3VL-2B-Instruct-Q4_K_M.gguf` (1.1 GB)
   - `mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf` (0.45 GB) - the part that sees
     the image; without `--mmproj` the model is text-only
3. Make it a key. By default llama-server accepts requests from **any web
   page** you visit (no key, CORS `*`), so a page could quietly use your
   model through `localhost`. Put a random key in a file, one line:

   ```powershell
   python -c "import secrets; print('sk-local-' + secrets.token_urlsafe(32))" |
     Out-File -Encoding ascii api-key.txt
   ```

   (`Out-File -Encoding ascii`, not `>`: in Windows PowerShell 5.1 `>`
   writes UTF-16, which llama-server reads as a different key.)

   and the same value in glance's `.env` as `LLAMA_API_KEY=...`.
4. Serve it:

   ```powershell
   llama-server -m Qwen3VL-2B-Instruct-Q4_K_M.gguf `
     --mmproj mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf `
     --host 127.0.0.1 --port 8080 --alias qwen3-vl:2b `
     -ngl 99 -np 1 -c 6144 -fa on -ctk q8_0 -ctv q8_0 `
     --api-key-file api-key.txt --cors-origins localhost --no-cors-credentials
   ```

   `-ngl 99` puts every layer on the GPU (leave it out for the CPU build).

   `-np 1` keeps the whole context for one request (the default splits it
   across slots); `-c 6144` fits a screenshot, the history and a full answer;
   the 8-bit KV cache halves its memory. A browser cannot attach the key
   without a CORS preflight, which `--cors-origins localhost` refuses.
5. In `config.yaml`: `base_url: "http://127.0.0.1:8080/v1"`,
   `model: "qwen3-vl:2b"` (matching `--alias`) and
   `api_key_env: LLAMA_API_KEY` - the variable's name, never the key.

`scripts/doctor.py` recognises it through `/v1/models`, sending the key, and
says so if the key is refused. Nothing starts the server for you: run it
before glance, or put a shortcut to it in `shell:startup`.

**Use the integrated GPU even if it is weak.** Measured on a 2-core Ryzen 3
3250U laptop (Radeon Vega 3, 8 GB of which 2 GB is reserved for graphics,
5400 rpm HDD), same model, same 1024 px screenshot:

| | CPU build | Vulkan build, `-ngl 99` |
|---|---|---|
| reading the screenshot | 5 tokens/s | 19 tokens/s |
| writing the answer | 4 tokens/s | 11 tokens/s |
| capture -> full answer | 5 min 14 s | **50 s** |
| follow-up question | 2 min 29 s* | **2.5 s** |
| loading the model | ~5 min | ~2 min |

Most of the CPU build's time was not computing at all: with the model in
system RAM the machine was swapping (~1,000 pages/s, disk 660% busy, CPU
46%). On an integrated GPU the model lives in the memory already reserved
for graphics, which otherwise sits idle.

\* before follow-ups kept the screenshot where it was first sent; now the
server reuses its cached prompt and processes only the new question.

---

## Distributing builds

Everything above builds on the user's own machine, which is why it needs no
code-signing. Shipping a **prebuilt** binary is a different problem, because
the downloaded file is quarantined:

| Target | Unsigned result | What it takes to fix |
|---|---|---|
| macOS `.app` / `.dmg` | "damaged and can't be opened" | Apple Developer ID + notarization — $99/yr |
| Windows `.exe` / `.msi` | SmartScreen "unrecognised app" | OV cert (warning fades with reputation) or EV cert (immediate, ~$300+/yr) |

For an open-source project the honest recommendation is **build-from-source as
the primary path**, which is what this document leads with. Publish prebuilt
binaries only once there is a reason to, and budget for the certificates — an
unsigned download is a worse first run than a two-line `git clone`.

---

## Troubleshooting

Run the doctor first. It checks the Python version, every import, both macOS
permissions *and* Input Monitoring, window-title readability, config validity,
whether the model endpoint is reachable, whether the model is actually pulled,
and port availability — each failure with its exact fix.

```bash
.venv/bin/python scripts/doctor.py
```

| Symptom | Cause |
|---|---|
| Hotkeys do nothing, no error | Input Monitoring not granted (separate from Accessibility) |
| "no config at config.yaml" | `cp config.example.yaml config.yaml` |
| Panel missing after dragging | menu bar → **Reset position** |
| Panel not over a fullscreen app | should not happen — glance runs as an accessory app for this; please report |
| Captures are blank/black | Screen Recording granted to your terminal, not to `glance.app` |
| Panel appears in its own captures | ScreenCaptureKit missing: `uv sync --extra sck` |
| Panel vanishes when another app is focused | should not happen — the watchdog re-asserts it; please report |
| Captures fail after a reboot | the model endpoint is not up: `scripts/launch_agent.py install --service ollama` |
| glance does not start at login | check both agents with `scripts/launch_agent.py status` and `--service ollama` |

Deeper background for any of these is in [NOTES.md](NOTES.md).
