"""Pick the vision model this machine can actually run, and set glance up for it.

    python scripts/pick_model.py            # report only
    python scripts/pick_model.py --apply    # write it into config.yaml
    python scripts/pick_model.py --apply --pull   # ...and `ollama pull` it

--apply creates config.yaml from config.example.yaml if there is none, and
otherwise edits only provider.model, provider.timeout_s and capture.max_edge
in place, so comments and every other setting survive.

Standard library only: the installers run this before anything else exists.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from glance import config_edit  # noqa: E402
from glance.hardware import TIERS, detect, recommend  # noqa: E402


def apply(model: str, timeout_s: int, max_edge: int) -> Path:
    if not (ROOT / "config.yaml").exists():
        print("created config.yaml from config.example.yaml")
    cfg = config_edit.update(ROOT, [
        ("provider", "model", f'"{model}"'),
        ("provider", "timeout_s", str(timeout_s)),
        ("capture", "max_edge", str(max_edge)),
    ])
    return cfg


def pull(model: str) -> int:
    exe = shutil.which("ollama")
    if not exe:
        print("\nollama is not installed (or not on PATH yet). Install it, then run:")
        print(f"  ollama pull {model}")
        print("  Windows: winget install Ollama.Ollama")
        print("  macOS:   brew install ollama   (or the app from ollama.com)")
        return 1
    print(f"\n$ ollama pull {model}   (resumable: rerun it if the download drops)")
    return subprocess.call([exe, "pull", model])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--apply", action="store_true", help="write the choice into config.yaml")
    ap.add_argument("--pull", action="store_true", help="ollama pull the chosen model")
    ap.add_argument("--model", help="override the choice (e.g. qwen3-vl:4b)")
    args = ap.parse_args(argv)

    hw = detect()
    rec = recommend(hw)
    model = args.model or rec.tier.model

    gpu = {"apple": "Apple Silicon (Metal)", "nvidia": f"{hw.gpu_name} ({hw.vram_gb:.0f} GB)"}
    print(f"machine : {hw.system} {hw.machine}, {hw.cpu_cores} logical cores, "
          f"{hw.ram_gb:.1f} GB RAM")
    print(f"gpu     : {gpu.get(hw.accelerator, 'none usable - CPU inference')}")
    print(f"model   : {model}" + ("  (your override)" if args.model else ""))
    print(f"runs on : {rec.runs_on}")
    for r in rec.reasons:
        print(f"  - {r}")
    print(f"config  : provider.timeout_s={rec.timeout_s}, capture.max_edge={rec.max_edge}")
    print("\nall tiers:  " + "   ".join(
        f"{t.model} ({t.disk_gb} GB disk, ~{t.peak_gb} GB peak)" for t in TIERS))
    if not rec.fits:
        print("\nwarning: no local tier fits comfortably. It may still run with "
              "everything else closed; a cloud endpoint is the other option "
              "(see INSTALL.md).")

    if args.apply:
        path = apply(model, rec.timeout_s, rec.max_edge)
        print(f"\nwrote {model} into {path.name}")
    if args.pull:
        return pull(model)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
