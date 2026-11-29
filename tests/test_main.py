"""main.py start-up that the pipeline tests do not reach."""
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def main_mod():
    spec = importlib.util.spec_from_file_location("glance_main", ROOT / "main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_console_less_start_gets_a_log_file(main_mod, tmp_path, monkeypatch):
    """pythonw.exe starts with sys.stdout/stderr None.

    uvicorn then crashed in its log formatter (sys.stdout.isatty()), so a
    sign-in shortcut never produced a running glance.
    """
    from glance import singleton

    monkeypatch.setattr(singleton, "runtime_dir", lambda: tmp_path)
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)

    path = main_mod.ensure_streams()
    try:
        assert path == tmp_path / "glance.log"
        assert sys.stdout is not None and sys.stderr is not None
        assert sys.stdout.isatty() is False  # what uvicorn asks
        print("hello from pythonw")
        assert "hello from pythonw" in path.read_text(encoding="utf-8")
    finally:
        sys.stdout.close()


def test_a_console_is_left_alone(main_mod):
    before = sys.stdout, sys.stderr
    assert main_mod.ensure_streams() is None
    assert (sys.stdout, sys.stderr) == before
