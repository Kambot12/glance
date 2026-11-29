"""What this machine can run, and which vision model to point glance at.

glance itself is 60 MB resident; the model is the whole requirement. The
recommendation is the largest qwen3-vl that fits with headroom, because that
is the family the prompts were tuned against and every size of it can see.

Where the model runs decides what "fits" means:

  Apple Silicon  GPU via Metal, sharing system RAM - the RAM is the budget
  NVIDIA         fast only if the model fits in VRAM; otherwise it spills to
                 the CPU and runs at CPU speed
  anything else  CPU, or an integrated GPU through llama.cpp's Vulkan build -
                 either way it is system RAM, so RAM is the budget

Only the standard library is used, so this runs before `uv sync` has.
"""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
from dataclasses import dataclass

GB = 1024**3


@dataclass(frozen=True)
class Tier:
    #: The name glance asks for: an Ollama tag, and the --alias the local
    #: llama-server is started with, so config.yaml reads the same either way.
    model: str
    disk_gb: float
    #: Total memory the model wants while answering an image: weights plus
    #: the vision encoder's activations and a working context. Measured for
    #: 8b (6.1 GB peak on an M1 Pro); the others scaled from their weights.
    peak_gb: float
    #: Size tag in Qwen's GGUF repo and file names: Qwen/Qwen3-VL-<tag>-
    #: Instruct-GGUF holds Qwen3VL-<tag>-Instruct-Q4_K_M.gguf and its mmproj.
    gguf: str = ""
    #: Solve mode must reason before it answers. A model writes one token at
    #: a time, so "lead with the answer" makes it commit before it has worked
    #: anything out; 2b then guessed (12 x 8 -> "112") and contradicted
    #: itself in the reasoning that followed. Larger tiers answer first fine.
    reason_first: bool = False

    @property
    def short(self) -> str:
        """'2b', '4b', ... - what people type: scripts/model.py install 4b."""
        return self.model.split(":", 1)[1]


#: Smallest first. All are vision models; text-only models (llama3.1,
#: deepseek-r1) cannot see the capture at all. disk_gb is the Q4_K_M model
#: plus its Q8_0 vision projector, as downloaded by scripts/model.py.
TIERS = (
    Tier("qwen3-vl:2b", 1.6, 2.6, "2B", reason_first=True),
    Tier("qwen3-vl:4b", 3.0, 4.2, "4B"),
    Tier("qwen3-vl:8b", 5.8, 6.6, "8B"),
    Tier("qwen3-vl:30b", 19.3, 21.0, "30B-A3B"),
)


def tier(name: str) -> Tier:
    """'4b', '4B', 'qwen3-vl:4b' -> the Tier. ValueError for anything else."""
    wanted = name.strip().lower()
    for t in TIERS:
        if wanted in (t.short, t.model, t.gguf.lower()):
            return t
    raise ValueError(
        f"unknown model size {name!r}; choose one of "
        + ", ".join(t.short for t in TIERS)
    )

#: Kept free for the OS, a browser and glance itself.
OS_RESERVE_GB = {"Darwin": 4.0, "Windows": 3.5, "Linux": 2.5}


@dataclass(frozen=True)
class Hardware:
    system: str
    machine: str
    cpu_cores: int
    ram_gb: float
    #: "apple", "nvidia" or None (CPU only)
    accelerator: str | None
    vram_gb: float = 0.0
    gpu_name: str | None = None


@dataclass(frozen=True)
class Recommendation:
    tier: Tier
    runs_on: str
    budget_gb: float
    reasons: tuple[str, ...]
    #: Suggested config.yaml values for this machine.
    timeout_s: int
    max_edge: int
    fits: bool = True


# ------------------------------------------------------------------ probe ---
def _ram_bytes() -> int:
    system = platform.system()
    if system == "Windows":
        import ctypes  # noqa: PLC0415

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(stat)
        ctypes.WinDLL("kernel32").GlobalMemoryStatusEx(ctypes.byref(stat))
        return int(stat.ullTotalPhys)
    if system == "Darwin":
        out = subprocess.run(
            ["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, check=False
        )
        return int(out.stdout.strip() or 0)
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (ValueError, OSError, AttributeError):
        return 0


def _nvidia() -> tuple[float, str] | None:
    """(VRAM GB, name) of the largest NVIDIA GPU, or None."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.run(
            [exe, "--query-gpu=memory.total,name", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    best = None
    for line in out.stdout.splitlines():
        mib, _, name = line.partition(",")
        try:
            gb = float(mib) / 1024
        except ValueError:
            continue
        if best is None or gb > best[0]:
            best = (gb, name.strip())
    return best


def detect() -> Hardware:
    system = platform.system()
    machine = platform.machine().lower()
    ram_gb = _ram_bytes() / GB
    cores = os.cpu_count() or 1
    if system == "Darwin" and machine == "arm64":
        return Hardware(system, machine, cores, ram_gb, "apple")
    nv = _nvidia()
    if nv:
        return Hardware(system, machine, cores, ram_gb, "nvidia", nv[0], nv[1])
    return Hardware(system, machine, cores, ram_gb, None)


# -------------------------------------------------------------- recommend ---
def _largest_fitting(budget_gb: float) -> Tier | None:
    fitting = [t for t in TIERS if t.peak_gb <= budget_gb]
    return fitting[-1] if fitting else None


def recommend(hw: Hardware) -> Recommendation:
    """Pure: the same Hardware always gives the same answer."""
    reserve = OS_RESERVE_GB.get(hw.system, 3.0)
    ram_budget = max(hw.ram_gb - reserve, 0.0)
    reasons: list[str] = []

    if hw.accelerator == "nvidia":
        on_gpu = _largest_fitting(hw.vram_gb - 0.5)
        if on_gpu is not None:
            reasons.append(
                f"{hw.gpu_name or 'NVIDIA GPU'} has {hw.vram_gb:.0f} GB VRAM; "
                f"{on_gpu.model} fits entirely on it"
            )
            return Recommendation(on_gpu, "GPU (CUDA)", hw.vram_gb, tuple(reasons),
                                  timeout_s=120, max_edge=1600)
        reasons.append(
            f"{hw.vram_gb:.0f} GB VRAM is too little for any tier, so the model "
            "runs on the CPU"
        )

    if hw.accelerator == "apple":
        runs_on = "GPU (Metal, shared memory)"
        reasons.append(f"Apple Silicon: the model shares the {hw.ram_gb:.0f} GB of RAM")
    else:
        runs_on = "CPU"
        if hw.accelerator is None:
            reasons.append("no NVIDIA or Apple GPU, so the model runs on the CPU")

    tier = _largest_fitting(ram_budget)
    fits = tier is not None
    if tier is None:
        tier = TIERS[0]
        reasons.append(
            f"{hw.ram_gb:.1f} GB RAM leaves {ram_budget:.1f} GB after the OS; even "
            f"{tier.model} wants {tier.peak_gb} GB, so close other apps first or "
            "use a cloud endpoint"
        )
    else:
        reasons.append(
            f"{hw.ram_gb:.1f} GB RAM leaves ~{ram_budget:.1f} GB for the model; "
            f"{tier.model} peaks around {tier.peak_gb} GB"
        )

    # Speed, not fit: CPU inference time grows with image size and shrinks
    # with cores, and a weak CPU needs both a smaller frame and more patience.
    if runs_on == "CPU":
        if hw.cpu_cores <= 4:
            timeout_s, max_edge = 900, 1024
            reasons.append(
                f"{hw.cpu_cores} logical cores: expect minutes per capture, so frames "
                "are downscaled to 1024 px and the timeout is raised to 15 min"
            )
        elif hw.cpu_cores <= 8:
            timeout_s, max_edge = 600, 1280
            reasons.append(f"{hw.cpu_cores} logical cores: frames capped at 1280 px")
        else:
            timeout_s, max_edge = 300, 1600
    else:
        timeout_s, max_edge = 120, 1600

    return Recommendation(tier, runs_on, ram_budget, tuple(reasons),
                          timeout_s=timeout_s, max_edge=max_edge, fits=fits)
