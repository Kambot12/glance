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
