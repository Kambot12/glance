"""The local model server: llama.cpp's llama-server running a Qwen3-VL GGUF.

Everything between "pick a size" and "glance gets answers" lives here, so the
installers and scripts/model.py stay thin:

  runtime   llama-server itself. Windows: llama.cpp's own release zip, the
            Vulkan build when any GPU is visible (integrated graphics
            included - measured 6x faster than CPU on a Radeon Vega 3), the
            CPU build otherwise. macOS: Homebrew's llama.cpp (Metal).
  model     Qwen's official GGUF: the Q4_K_M weights plus the Q8_0 vision
            projector (the part that sees the image). Checksums come from
            the Hugging Face API, and nothing is used until it matches.
  lock      llama-server answers any web page by default (no key, CORS *).
            It is started with a random API key and --cors-origins
            localhost, bound to 127.0.0.1. glance gets the key through .env.
  link      config.yaml is pointed at the server, and provider.local_server
            makes glance start it on launch - so starting glance is enough.

Files live in the per-user runtime directory (%LOCALAPPDATA%\\glance on
Windows, ~/Library/Application Support/glance on macOS), outside the
checkout, so updating or re-cloning glance keeps the downloads.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path

from glance.hardware import Tier

#: Pinned so every install runs a build that has been run with glance.
#: Bump deliberately, after checking a capture and a follow-up still work.
LLAMA_BUILD = "b12818"
LLAMA_RELEASE = "https://api.github.com/repos/ggml-org/llama.cpp/releases/tags/{build}"
HF_TREE = "https://huggingface.co/api/models/{repo}/tree/main"
HF_FILE = "https://huggingface.co/{repo}/resolve/main/{name}"

HOST = "127.0.0.1"
PORT = 8080
#: One ~600-token screenshot, the prompt, six exchanges of history and an answer.
CTX = 6144
KEY_ENV = "LLAMA_API_KEY"
USER_AGENT = "glance-installer"

IS_WINDOWS = platform.system() == "Windows"
IS_MAC = platform.system() == "Darwin"


# ------------------------------------------------------------------ paths ---
def home() -> Path:
    from glance import singleton  # noqa: PLC0415

    return singleton.runtime_dir()


def models_dir() -> Path:
    return home() / "models"


def server_dir() -> Path:
    d = home() / "server"
    d.mkdir(parents=True, exist_ok=True)
    return d


def key_file() -> Path:
    return server_dir() / "api-key.txt"


def state_file() -> Path:
    return server_dir() / "state.json"


def log_file() -> Path:
    return server_dir() / "llama-server.log"


@dataclass
class State:
    """What scripts/model.py installed, and what glance should start."""

    model: str          # alias, e.g. "qwen3-vl:2b"
    model_path: str
    mmproj_path: str
    server: str         # llama-server executable
    gpu: bool
    port: int = PORT
    pid: int | None = None

    def save(self) -> None:
        state_file().write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")

    @classmethod
    def load(cls) -> "State | None":
        try:
            return cls(**json.loads(state_file().read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            return None


# -------------------------------------------------------------- downloads ---
def _say(msg: str) -> None:
    print(msg, flush=True)


def _get_json(url: str) -> dict | list:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    last = None
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except (urllib.error.URLError, OSError, ValueError) as e:
            last = e
            time.sleep(2 + 2 * attempt)
    raise RuntimeError(f"could not read {url}: {last}")


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass(frozen=True)
class Remote:
    name: str
    url: str
    size: int
    sha256: str


def _size(n: float) -> str:
    return f"{n / 1e9:.2f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB"


def _eta(seconds: float) -> str:
    if seconds >= 3600:
        return f"{seconds / 3600:.1f} h"
    if seconds >= 90:
        return f"{seconds / 60:.0f} min"
    return f"{seconds:.0f} s"


#: Ignore the measured rate until this many seconds of download have been
#: timed. Below it the sample is too short to mean anything.
RATE_SETTLE_S = 1.0


def progress_line(label: str, have: int, total: int, rate: float) -> str:
    """'  weights:  42.0%  465 MB of 1.11 GB  1.3 MB/s  ~8 min left'"""
    left = f"~{_eta((total - have) / rate)} left" if rate > 0 and have < total else ""
    return (f"  {label}: {100 * have / total:5.1f}%  {_size(have)} of {_size(total)}"
            f"  {rate / 1e6:.1f} MB/s  {left}")


def download(remote: Remote, dest: Path, label: str, retries: int = 80) -> Path:
    """Fetch remote to dest, resuming after every dropped connection.

    Written for slow, flaky links - the machine this was first run on got
    ~80 KB/s with resets every few minutes - so a drop costs only the bytes
    in flight. The file appears at dest only once its SHA-256 matches.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size == remote.size:
        if sha256_of(dest) == remote.sha256:
            _say(f"  {label}: already downloaded")
            return dest
        dest.unlink()
    part = dest.with_name(dest.name + ".part")

    def have_bytes() -> int:
        return part.stat().st_size if part.exists() else 0

    for attempt in range(1, retries + 1):
        have = have_bytes()
        if have > remote.size:
            part.unlink()
            have = 0
        if have == remote.size:
            break
        headers = {"User-Agent": USER_AGENT}
        if have:
            headers["Range"] = f"bytes={have}-"
        try:
            req = urllib.request.Request(remote.url, headers=headers)
            with urllib.request.urlopen(req, timeout=60) as r:
                if have and r.status != 206:
                    have = 0  # server ignored the range: start over
                with open(part, "ab" if have else "wb") as f:
                    t0, done0, last = time.monotonic(), have, 0.0
                    while chunk := r.read(1 << 20):
                        f.write(chunk)
                        have += len(chunk)
                        now = time.monotonic()
                        if now - last >= 1 or have == remote.size:
                            # A rate is only meaningful once enough time has
                            # passed to measure one. max(elapsed, 1e-6) avoids
                            # the ZeroDivisionError and reports nonsense
                            # instead: the first sample timed a single 1 MB
                            # chunk over microseconds and printed 2038 MB/s
                            # with "~0 s left" at 2.5% done. progress_line
                            # omits the rate and the estimate when rate is 0,
                            # which is the honest thing to show until there is
                            # something worth reporting.
                            elapsed = now - t0
                            rate = (
                                (have - done0) / elapsed
                                if elapsed >= RATE_SETTLE_S
                                else 0.0
                            )
                            # \r rewrites the one line; the padding wipes a
                            # longer previous one.
                            print("\r" + progress_line(label, have, remote.size, rate).ljust(78),
                                  end="", flush=True)
                            last = now
            print()
        except (urllib.error.URLError, OSError) as e:
            print()
            wait = min(30, 2 * attempt)
            _say(f"  {label}: connection dropped ({e}); resuming in {wait}s"
                 f" [{attempt}/{retries}]")
            time.sleep(wait)
    if have_bytes() != remote.size:
        raise RuntimeError(f"{label}: gave up after {retries} attempts; run it again to resume")
    _say(f"  {label}: verifying")
    got = sha256_of(part)
    if got != remote.sha256:
        part.unlink()
        raise RuntimeError(
            f"{label}: checksum mismatch (got {got[:12]}..., expected "
            f"{remote.sha256[:12]}...); the partial file was deleted, run it again"
        )
    part.replace(dest)
    return dest


# ----------------------------------------------------------------- models ---
def hf_repo(tier: Tier) -> str:
    return f"Qwen/Qwen3-VL-{tier.gguf}-Instruct-GGUF"


def remote_files(tier: Tier) -> tuple[Remote, Remote]:
    """(weights, vision projector) for a tier, with sizes and checksums."""
    repo = hf_repo(tier)
    want = {
        f"Qwen3VL-{tier.gguf}-Instruct-Q4_K_M.gguf": "model",
        f"mmproj-Qwen3VL-{tier.gguf}-Instruct-Q8_0.gguf": "mmproj",
    }
    found: dict[str, Remote] = {}
    for f in _get_json(HF_TREE.format(repo=repo)):
        role = want.get(f.get("path", ""))
        sha = (f.get("lfs") or {}).get("oid")
        if role and sha:
            found[role] = Remote(f["path"], HF_FILE.format(repo=repo, name=f["path"]),
                                 int(f["size"]), sha)
    missing = set(want.values()) - set(found)
    if missing:
        raise RuntimeError(f"{repo} no longer has the expected {', '.join(sorted(missing))} file")
    return found["model"], found["mmproj"]


def installed(tier: Tier) -> tuple[Path, Path] | None:
    d = models_dir() / tier.gguf
    model = d / f"Qwen3VL-{tier.gguf}-Instruct-Q4_K_M.gguf"
    mmproj = d / f"mmproj-Qwen3VL-{tier.gguf}-Instruct-Q8_0.gguf"
    return (model, mmproj) if model.exists() and mmproj.exists() else None


def install_model(tier: Tier) -> tuple[Path, Path]:
    # A file only gets its final name once its checksum matched, so an
    # installed tier needs no network - `model.py use` works offline.
    have = installed(tier)
    if have:
        _say(f"model {tier.model}: already installed")
        return have
    model, mmproj = remote_files(tier)
    d = models_dir() / tier.gguf
    _say(f"model {tier.model}: {(model.size + mmproj.size) / 1e9:.1f} GB from {hf_repo(tier)}")
    return (download(model, d / model.name, "weights"),
            download(mmproj, d / mmproj.name, "vision"))


# ---------------------------------------------------------------- runtime ---
def _extract(zip_path: Path, dest: Path) -> None:
    dest = dest.resolve()
    with zipfile.ZipFile(zip_path) as z:
        for member in z.namelist():
            target = (dest / member).resolve()
            if dest not in target.parents and target != dest:
                raise RuntimeError(f"refusing to extract {member!r} outside {dest}")
        z.extractall(dest)


def has_gpu_devices(server: str) -> bool:
    """Whether this llama-server build sees a GPU it can use."""
    try:
        out = subprocess.run([server, "--list-devices"], capture_output=True, text=True,
                             timeout=120, creationflags=_NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(re.search(r"^\s*(Vulkan|CUDA|Metal|MTL)\d*\s*:", out, re.M))


def _windows_runtime(prefer_gpu: bool) -> tuple[str, bool]:
    release = _get_json(LLAMA_RELEASE.format(build=LLAMA_BUILD))
    assets = {a["name"]: a for a in release.get("assets", [])}
    flavors = (["vulkan"] if prefer_gpu else []) + ["cpu"]
    for flavor in flavors:
        name = f"llama-{LLAMA_BUILD}-bin-win-{flavor}-x64.zip"
        a = assets.get(name)
        digest = (a or {}).get("digest") or ""
        if not a or not digest.startswith("sha256:"):
            raise RuntimeError(f"llama.cpp {LLAMA_BUILD} has no verifiable {name}")
        dest = home() / "llama" / f"{LLAMA_BUILD}-{flavor}"
        server = dest / "llama-server.exe"
        if not server.exists():
            _say(f"llama.cpp {LLAMA_BUILD} ({flavor} build)")
            z = download(Remote(name, a["browser_download_url"], int(a["size"]),
                                digest.split(":", 1)[1]),
                         home() / "downloads" / name, "llama.cpp")
            _extract(z, dest)
        if flavor == "cpu":
            return str(server), False
        if has_gpu_devices(str(server)):
            _say("  GPU found: the model will run on it")
            return str(server), True
        _say("  no usable GPU: falling back to the CPU build")
    raise AssertionError("unreachable")


def _mac_runtime() -> tuple[str, bool]:
    exe = shutil.which("llama-server")
    if not exe:
        brew = shutil.which("brew")
        if not brew:
            raise RuntimeError(
                "llama.cpp is not installed and Homebrew is not available.\n"
                "Install Homebrew (https://brew.sh), then run this again."
            )
        _say("llama.cpp: brew install llama.cpp")
        subprocess.run([brew, "install", "llama.cpp"], check=True)
        exe = shutil.which("llama-server")
    if not exe:
        raise RuntimeError("brew installed llama.cpp but llama-server is not on PATH")
    return exe, platform.machine() == "arm64" or has_gpu_devices(exe)


def install_runtime(prefer_gpu: bool = True) -> tuple[str, bool]:
    """(llama-server path, runs on GPU)."""
    if IS_WINDOWS:
        return _windows_runtime(prefer_gpu)
    if IS_MAC:
        return _mac_runtime()
    exe = shutil.which("llama-server")
    if not exe:
        raise RuntimeError(
            "install llama.cpp so llama-server is on PATH "
            "(https://github.com/ggml-org/llama.cpp), then run this again"
        )
    return exe, prefer_gpu and has_gpu_devices(exe)


# ------------------------------------------------------------------- lock ---
def ensure_key() -> str:
    """The server's API key, created once and reused, so re-running the
    installer does not lock out a glance that is already running."""
    path = key_file()
    if path.exists():
        for line in path.read_text(encoding="ascii").splitlines():
            if line.strip() and not line.startswith("#"):
                return line.strip()
    key = "sk-local-" + secrets.token_urlsafe(32)
    # ASCII and one key per line: llama-server's --api-key-file format.
    path.write_text("# glance's key for its local llama-server; copied to .env as "
                    f"{KEY_ENV}\n{key}\n", encoding="ascii")
    if not IS_WINDOWS:
        path.chmod(0o600)
    return key


# ------------------------------------------------------------------- link ---
def link(root: Path, tier: Tier, timeout_s: int, max_edge: int) -> Path:
    """Point root/config.yaml and root/.env at the local server."""
    from glance import config_edit  # noqa: PLC0415

    config_edit.set_env(root, KEY_ENV, ensure_key())
    path = config_edit.update(root, [
        ("provider", "base_url", f'"http://{HOST}:{PORT}/v1"'),
        ("provider", "model", f'"{tier.model}"'),
        ("provider", "api_key_env", KEY_ENV),
        ("provider", "local_server", "true"),
        ("provider", "timeout_s", str(timeout_s)),
        ("capture", "max_edge", str(max_edge)),
    ])
    # Small models must reason before answering; switching to a larger tier
    # puts the shipped answer-first wording back.
    style = config_edit.set_solve_style(root, tier.reason_first)
    if style == "custom":
        _say("solve mode: your own prompt, left as it is")
    elif tier.reason_first:
        _say(f"solve mode: works the answer out before giving it ({tier.short} needs that)")
    elif style == "changed":
        _say("solve mode: answers first again (the default for this size)")
    return path


# ----------------------------------------------------------------- server ---
_NO_WINDOW = 0x08000000 if IS_WINDOWS else 0          # CREATE_NO_WINDOW
_NEW_GROUP = 0x00000200 if IS_WINDOWS else 0          # CREATE_NEW_PROCESS_GROUP


def command(state: State) -> list[str]:
    cmd = [
        state.server,
        "-m", state.model_path,
        "--mmproj", state.mmproj_path,
        "--host", HOST, "--port", str(state.port),
        "--alias", state.model,
        # one slot keeps the whole context for the one request glance makes
        "-np", "1", "-c", str(CTX),
        # 8-bit KV cache: half the memory, which matters on small machines
        "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0",
        # the lock: a key, and no other origin may read the responses
        "--api-key-file", str(key_file()),
        "--cors-origins", "localhost", "--no-cors-credentials",
        "--no-webui",
    ]
    if state.gpu:
        cmd[1:1] = ["-ngl", "99"]
    return cmd


def health(port: int = PORT) -> str:
    """'ready', 'loading', 'other' (something else has the port) or 'down'."""
    try:
        with urllib.request.urlopen(f"http://{HOST}:{port}/health", timeout=3) as r:
            body = json.loads(r.read() or b"{}")
            return "ready" if body.get("status") == "ok" else "other"
    except urllib.error.HTTPError as e:
        if e.code == 503:
            return "loading"
        return "other"
    except (urllib.error.URLError, OSError, ValueError):
        return "down"


def _is_our_server(pid: int, exe: str) -> bool:
    if IS_WINDOWS:
        from glance import platform_win  # noqa: PLC0415

        path = platform_win.process_image_path(pid)
        return bool(path) and Path(path).name.lower() == Path(exe).name.lower()
    try:
        out = subprocess.run(["ps", "-p", str(pid), "-o", "comm="], capture_output=True,
                             text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return False
    return Path(out).name == Path(exe).name


def start(state: State) -> int:
    """Start llama-server detached and hidden; it outlives glance, so
    restarting glance does not reload the model."""
    log = open(log_file(), "ab")  # noqa: SIM115 - handed to the child
    kwargs: dict = {"stdout": log, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL}
    if IS_WINDOWS:
        kwargs["creationflags"] = _NO_WINDOW | _NEW_GROUP
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(command(state), cwd=str(server_dir()), **kwargs)
    log.close()
    state.pid = proc.pid
    state.save()
    return proc.pid


def stop() -> bool:
    state = State.load()
    if not state or not state.pid or not _is_our_server(state.pid, state.server):
        return False
    try:
        if IS_WINDOWS:
            # os.kill on Windows is TerminateProcess - what is wanted here,
            # and only after the PID was checked to be our llama-server.
            os.kill(state.pid, 15)
        else:
            import signal  # noqa: PLC0415

            os.kill(state.pid, signal.SIGTERM)
    except OSError:
        return False
    state.pid = None
    state.save()
    deadline = time.monotonic() + 15
    while health(state.port) != "down" and time.monotonic() < deadline:
        time.sleep(0.5)
    return True


def ensure_running() -> str:
    """Start the server unless it is already up. Never blocks on the load."""
    status = health()
    if status in ("ready", "loading"):
        return f"model server {status}"
    if status == "other":
        return f"port {PORT} is in use by something other than llama-server"
    state = State.load()
    if state is None:
        return "no local model installed: run  python scripts/model.py install"
    for p in (state.server, state.model_path, state.mmproj_path):
        if not Path(p).exists() and not shutil.which(p):
            return f"local model files are missing ({p}): run  python scripts/model.py install"
    pid = start(state)
    return f"model server starting (pid {pid}); first load takes a minute or two"


def wait_ready(timeout_s: float = 900, every_s: float = 3) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        status = health()
        if status == "ready":
            return True
        if status == "other":
            return False
        time.sleep(every_s)
    return False


def install(tier: Tier, root: Path, *, timeout_s: int, max_edge: int,
            prefer_gpu: bool = True) -> State:
    """Runtime + model + key + config. Does not start anything."""
    server, gpu = install_runtime(prefer_gpu)
    model, mmproj = install_model(tier)
    state = State(model=tier.model, model_path=str(model), mmproj_path=str(mmproj),
                  server=server, gpu=gpu)
    state.save()
    link(root, tier, timeout_s, max_edge)
    return state


if __name__ == "__main__":  # pragma: no cover
    print(ensure_running(), file=sys.stderr)
