"""The local model server: download, lock, link. No network, no real server."""
import hashlib
import http.server
import threading
from pathlib import Path

import pytest

from glance import local_model as lm
from glance.config import load_config
from glance.hardware import tier

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setattr(lm, "home", lambda: tmp_path / "runtime")
    (tmp_path / "runtime").mkdir()


# ------------------------------------------------------------------ lock ---
def test_the_server_is_locked_to_this_machine_and_a_key():
    state = lm.State("qwen3-vl:2b", "m.gguf", "p.gguf", "llama-server", gpu=False)
    cmd = lm.command(state)
    joined = " ".join(cmd)
    assert "--host 127.0.0.1" in joined
    assert "--api-key-file" in cmd and "--cors-origins localhost" in joined
    assert "--no-cors-credentials" in cmd
    assert "--alias qwen3-vl:2b" in joined
    assert "-ngl" not in cmd


def test_gpu_installs_offload_every_layer():
    cmd = lm.command(lm.State("qwen3-vl:2b", "m", "p", "llama-server", gpu=True))
    assert cmd[1:3] == ["-ngl", "99"]


def test_the_key_is_made_once_and_kept():
    """Re-running the installer must not lock out a glance already running."""
    first = lm.ensure_key()
    assert first.startswith("sk-local-") and len(first) > 40
    assert lm.ensure_key() == first
    text = lm.key_file().read_text(encoding="ascii")  # llama-server reads ASCII
    assert text.splitlines()[-1] == first


# ------------------------------------------------------------------ link ---
def test_link_points_glance_at_the_server_and_keeps_the_key_out_of_config(tmp_path):
    (tmp_path / "config.example.yaml").write_text(
        (ROOT / "config.example.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    lm.link(tmp_path, tier("4b"), timeout_s=300, max_edge=1280)

    cfg = load_config(tmp_path / "config.yaml")
    assert cfg.provider.base_url == "http://127.0.0.1:8080/v1"
    assert cfg.provider.model == "qwen3-vl:4b"
    assert cfg.provider.api_key_env == "LLAMA_API_KEY"
    assert cfg.provider.local_server is True
    assert cfg.capture.max_edge == 1280

    key = lm.ensure_key()
    assert key not in (tmp_path / "config.yaml").read_text(encoding="utf-8")
    assert f"LLAMA_API_KEY={key}" in (tmp_path / ".env").read_text(encoding="utf-8")


def test_relinking_replaces_rather_than_duplicates(tmp_path):
    (tmp_path / "config.example.yaml").write_text(
        (ROOT / "config.example.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    lm.link(tmp_path, tier("2b"), timeout_s=900, max_edge=1024)
    lm.link(tmp_path, tier("8b"), timeout_s=120, max_edge=1600)
    text = (tmp_path / "config.yaml").read_text(encoding="utf-8")
    assert text.count("local_server:") == 1 and text.count("api_key_env: LLAMA") == 1
    assert load_config(tmp_path / "config.yaml").provider.model == "qwen3-vl:8b"
    assert (tmp_path / ".env").read_text(encoding="utf-8").count("LLAMA_API_KEY=") == 1


# -------------------------------------------------------------- download ---
class _Flaky(http.server.BaseHTTPRequestHandler):
    """Serves BODY with Range support, dropping the first two connections."""

    BODY = bytes(range(256)) * 4096  # 1 MiB
    drops = 2

    def do_GET(self):  # noqa: N802
        start = 0
        rng = self.headers.get("Range")
        if rng:
            start = int(rng.split("=")[1].split("-")[0])
        self.send_response(206 if rng else 200)
        self.send_header("Content-Length", str(len(self.BODY) - start))
        self.end_headers()
        chunk = self.BODY[start:]
        if _Flaky.drops:
            _Flaky.drops -= 1
            self.wfile.write(chunk[: len(chunk) // 3])  # then hang up mid-file
            self.wfile.flush()
            self.connection.close()
            return
        self.wfile.write(chunk)

    def log_message(self, *a):
        pass


@pytest.fixture
def flaky_server():
    _Flaky.drops = 2
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Flaky)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/f"
    srv.shutdown()


def test_download_resumes_after_drops_and_verifies(flaky_server, tmp_path, monkeypatch):
    monkeypatch.setattr(lm.time, "sleep", lambda s: None)
    body = _Flaky.BODY
    remote = lm.Remote("f", flaky_server, len(body), hashlib.sha256(body).hexdigest())
    out = lm.download(remote, tmp_path / "f.gguf", "test")
    assert out.read_bytes() == body
    assert not (tmp_path / "f.gguf.part").exists()


def test_a_bad_checksum_never_reaches_the_final_name(flaky_server, tmp_path, monkeypatch):
    monkeypatch.setattr(lm.time, "sleep", lambda s: None)
    remote = lm.Remote("f", flaky_server, len(_Flaky.BODY), "0" * 64)
    with pytest.raises(RuntimeError, match="checksum mismatch"):
        lm.download(remote, tmp_path / "f.gguf", "test")
    assert not (tmp_path / "f.gguf").exists()
    assert not (tmp_path / "f.gguf.part").exists()


# ---------------------------------------------------------------- server ---
def test_ensure_running_explains_a_missing_install(monkeypatch):
    monkeypatch.setattr(lm, "health", lambda port=lm.PORT: "down")
    assert "model.py install" in lm.ensure_running()


def test_ensure_running_leaves_a_running_server_alone(monkeypatch):
    monkeypatch.setattr(lm, "health", lambda port=lm.PORT: "loading")
    monkeypatch.setattr(lm, "start", lambda s: pytest.fail("started a second server"))
    assert lm.ensure_running() == "model server loading"


def test_someone_elses_port_is_reported_not_fought_over(monkeypatch):
    monkeypatch.setattr(lm, "health", lambda port=lm.PORT: "other")
    assert "in use by something other" in lm.ensure_running()


def test_extract_refuses_paths_outside_the_target(tmp_path):
    import zipfile

    z = tmp_path / "evil.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("../outside.txt", "x")
    with pytest.raises(RuntimeError, match="outside"):
        lm._extract(z, tmp_path / "dest")
    assert not (tmp_path / "outside.txt").exists()
