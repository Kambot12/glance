"""Model recommendation: the right qwen3-vl for the machine it lands on."""
import importlib.util
from pathlib import Path

import pytest

from glance.hardware import Hardware, detect, recommend

ROOT = Path(__file__).resolve().parents[1]


def hw(ram, *, system="Windows", cores=8, accel=None, vram=0.0):
    return Hardware(system, "amd64", cores, ram, accel, vram, "GPU" if accel else None)


@pytest.mark.parametrize(
    "machine,model",
    [
        (hw(6), "qwen3-vl:2b"),                     # this repo's first Windows box
        (hw(8), "qwen3-vl:4b"),
        (hw(16), "qwen3-vl:8b"),
        (hw(32), "qwen3-vl:30b"),
        (hw(16, system="Darwin", accel="apple"), "qwen3-vl:8b"),   # what it was tuned on
        (hw(8, system="Darwin", accel="apple"), "qwen3-vl:2b"),
        (hw(16, accel="nvidia", vram=8), "qwen3-vl:8b"),
        (hw(32, accel="nvidia", vram=4), "qwen3-vl:2b"),         # VRAM, not RAM, decides
    ],
)
def test_largest_tier_that_fits(machine, model):
    assert recommend(machine).tier.model == model


def test_a_gpu_too_small_for_any_tier_falls_back_to_ram():
    rec = recommend(hw(16, accel="nvidia", vram=2))
    assert rec.runs_on == "CPU"
    assert rec.tier.model == "qwen3-vl:8b"


def test_tiny_machine_still_gets_the_smallest_model_with_a_warning():
    rec = recommend(hw(4))
    assert rec.tier.model == "qwen3-vl:2b"
    assert rec.fits is False


def test_weak_cpu_gets_smaller_frames_and_more_patience():
    slow, fast = recommend(hw(16, cores=4)), recommend(hw(16, cores=16))
    assert slow.max_edge < fast.max_edge
    assert slow.timeout_s > fast.timeout_s


def test_gpu_keeps_the_default_frame_size():
    assert recommend(hw(16, system="Darwin", accel="apple")).max_edge == 1600


def test_detect_reads_this_machine():
    me = detect()
    assert me.ram_gb > 0.5 and me.cpu_cores >= 1


# ------------------------------------------------------- config editing ---
def _pick_model():
    spec = importlib.util.spec_from_file_location("pick_model", ROOT / "scripts/pick_model.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_apply_edits_only_the_three_keys_and_keeps_comments(tmp_path, monkeypatch):
    pm = _pick_model()
    monkeypatch.setattr(pm, "ROOT", tmp_path)
    example = (ROOT / "config.example.yaml").read_text(encoding="utf-8")
    (tmp_path / "config.example.yaml").write_text(example, encoding="utf-8")

    pm.apply("qwen3-vl:2b", 900, 1024)
    out = (tmp_path / "config.yaml").read_text(encoding="utf-8")

    assert 'model: "qwen3-vl:2b"' in out
    assert "timeout_s: 900" in out
    assert "max_edge: 1024" in out
    before = [line for line in example.splitlines() if line.lstrip().startswith("#")]
    after = [line for line in out.splitlines() if line.lstrip().startswith("#")]
    assert before == after
    assert len(out.splitlines()) == len(example.splitlines())

    from glance.config import load_config

    assert load_config(tmp_path / "config.yaml").provider.model == "qwen3-vl:2b"


# ------------------------------------------------------ graphics detection ---
from glance.hardware import classify, describe  # noqa: E402


@pytest.mark.parametrize(
    "name,vendor,integrated",
    [
        ("AMD Radeon(TM) Graphics", "amd", True),          # Ryzen APU (the test laptop)
        ("AMD Radeon(TM) Vega 8 Graphics", "amd", True),
        ("AMD Radeon RX 6600", "amd", False),
        ("AMD Radeon RX 7900 XTX", "amd", False),
        ("AMD Radeon Pro W6800", "amd", False),
        ("Intel(R) UHD Graphics 620", "intel", True),
        ("Intel(R) Iris(R) Xe Graphics", "intel", True),
        ("Intel(R) Arc(TM) Graphics", "intel", True),       # Core Ultra iGPU
        ("Intel(R) Arc(TM) A770 Graphics", "intel", False),
        ("Intel(R) Arc(TM) B580 Graphics", "intel", False),
        ("NVIDIA GeForce RTX 3060", "nvidia", False),
    ],
)
def test_integrated_and_discrete_graphics_are_told_apart(name, vendor, integrated):
    assert classify(name, vendor) is integrated


def test_the_test_laptop_runs_2b_on_its_integrated_gpu():
    """Ryzen 3 3250U, 5.9 GB usable, Radeon Vega 3 with 2 GB reserved.

    Counting RAM alone said even 2b would not fit, yet 2b runs there with
    1.1 GB of RAM to spare - its weights live in the graphics reserve.
    """
    rec = recommend(Hardware("Windows", "amd64", 4, 5.9, "igpu", 2.0, "AMD Radeon(TM) Graphics"))
    assert rec.tier.model == "qwen3-vl:2b"
    assert rec.fits is True
    assert "integrated GPU" in rec.runs_on


def test_a_small_reserve_adds_nothing():
    """Intel iGPUs reserve ~128 MB; they must not push a machine up a size."""
    plain = recommend(hw(8))
    igpu = recommend(Hardware("Windows", "amd64", 8, 8, "igpu", 0.125, "Intel(R) UHD Graphics"))
    assert igpu.tier == plain.tier


def test_a_discrete_radeon_is_sized_by_its_own_memory():
    rec = recommend(Hardware("Windows", "amd64", 12, 16, "gpu", 8.0, "AMD Radeon RX 6600"))
    assert rec.tier.model == "qwen3-vl:8b"
    assert rec.runs_on == "GPU (AMD Radeon RX 6600)"


def test_the_installer_shows_cpu_ram_and_graphics():
    lines = describe(Hardware("Windows", "amd64", 4, 5.9, "igpu", 2.0,
                              "AMD Radeon(TM) Graphics", "AMD Ryzen 3 3250U"))
    text = "\n".join(lines)
    assert "AMD Ryzen 3 3250U" in text and "5.9 GB" in text
    assert "AMD Radeon(TM) Graphics" in text and "integrated" in text
    assert "none the model can use" in "\n".join(describe(hw(8)))


def test_detect_finds_this_machines_graphics_if_any():
    me = detect()
    assert me.accelerator in (None, "apple", "nvidia", "gpu", "igpu")
    assert me.cpu_name
    if me.accelerator:
        assert me.gpu_name
