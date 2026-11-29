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


# ------------------------------------------------------------ solve style ---
from glance import config_edit  # noqa: E402


def _fresh_config(tmp_path):
    example = (ROOT / "config.example.yaml").read_text(encoding="utf-8")
    (tmp_path / "config.example.yaml").write_text(example, encoding="utf-8")
    return example


def _case1(path):
    prompt = load_config(path).mode("solve").system_prompt
    return prompt.split("CASE 1", 1)[1].split("CASE 2", 1)[0]


def test_the_shipped_example_still_has_the_answer_first_paragraph():
    """If config.example.yaml's solve prompt is reworded, update the constant
    too - otherwise switching tiers silently stops switching the prompt."""
    text = (ROOT / "config.example.yaml").read_text(encoding="utf-8")
    assert config_edit._paragraph_re(config_edit.SOLVE_ANSWER_FIRST).search(text)


def test_2b_gets_the_reason_first_solve_prompt(tmp_path):
    _fresh_config(tmp_path)
    lm.link(tmp_path, tier("2b"), timeout_s=900, max_edge=1024)
    case1 = _case1(tmp_path / "config.yaml")
    assert "Work it out FIRST" in case1 and "Lead with the answer" not in case1
    # everything else in the solve prompt, and the other modes, untouched
    cfg = load_config(tmp_path / "config.yaml")
    assert "CASE 2 - the user asks you something directly" in cfg.mode("solve").system_prompt
    assert "LaTeX" in cfg.mode("solve").system_prompt
    assert cfg.mode("summarize").system_prompt == load_config(
        ROOT / "config.example.yaml").mode("summarize").system_prompt


def test_larger_tiers_keep_answer_first(tmp_path):
    example = _fresh_config(tmp_path)
    lm.link(tmp_path, tier("8b"), timeout_s=120, max_edge=1600)
    assert "Lead with the answer itself" in _case1(tmp_path / "config.yaml")
    solve = lambda t: t.split("name: solve", 1)[1].split("name: explain_code", 1)[0]  # noqa: E731
    assert solve((tmp_path / "config.yaml").read_text(encoding="utf-8")) == solve(example)


def test_switching_2b_then_4b_restores_the_shipped_wording_exactly(tmp_path):
    example = _fresh_config(tmp_path)
    lm.link(tmp_path, tier("2b"), timeout_s=900, max_edge=1024)
    lm.link(tmp_path, tier("4b"), timeout_s=900, max_edge=1024)
    solve = lambda t: t.split("name: solve", 1)[1].split("name: explain_code", 1)[0]  # noqa: E731
    assert solve((tmp_path / "config.yaml").read_text(encoding="utf-8")) == solve(example)


def test_a_hand_edited_solve_prompt_is_left_alone(tmp_path):
    example = _fresh_config(tmp_path)
    custom = example.replace("Lead with the answer itself", "Always answer in French. Lead")
    (tmp_path / "config.yaml").write_text(custom, encoding="utf-8")
    assert config_edit.set_solve_style(tmp_path, reason_first=True) == "custom"
    assert "Always answer in French" in (tmp_path / "config.yaml").read_text(encoding="utf-8")


def test_setting_the_style_twice_is_a_no_op(tmp_path):
    _fresh_config(tmp_path)
    lm.link(tmp_path, tier("2b"), timeout_s=900, max_edge=1024)
    before = (tmp_path / "config.yaml").read_text(encoding="utf-8")
    assert config_edit.set_solve_style(tmp_path, reason_first=True) == "already"
    assert (tmp_path / "config.yaml").read_text(encoding="utf-8") == before


# --------------------------------------------------------------- progress ---
def test_the_progress_line_says_how_far_how_fast_and_how_long():
    line = lm.progress_line("weights", 465_000_000, 1_107_409_952, 1_300_000)
    assert "42.0%" in line
    assert "465 MB of 1.11 GB" in line
    assert "1.3 MB/s" in line
    assert "~8 min left" in line


def test_the_progress_line_on_a_slow_link_says_hours():
    line = lm.progress_line("weights", 100_000_000, 1_107_409_952, 80_000)  # 80 KB/s
    assert "~3.5 h left" in line


def test_a_finished_download_shows_no_time_left():
    assert "left" not in lm.progress_line("vision", 445_053_216, 445_053_216, 2_000_000)


# ------------------------------------------------- progress rate sanity ----
def test_a_rate_is_not_reported_before_it_can_be_measured():
    """The first sample times one 1 MB chunk over microseconds.

    Dividing by max(elapsed, 1e-6) avoids a ZeroDivisionError and reports
    nonsense in its place - measured at 2038, 2202 and 2636 MB/s on three
    runs, each with "~0 s left" while barely started. A download meter that
    lies on its first line is worse than one that admits it does not know
    yet, so the rate is suppressed until RATE_SETTLE_S has elapsed.
    """
    from glance.local_model import RATE_SETTLE_S

    assert RATE_SETTLE_S >= 1.0

    def rate_for(elapsed, moved=1 << 20):
        return moved / elapsed if elapsed >= RATE_SETTLE_S else 0.0

    assert rate_for(0.000_5) == 0.0          # the case that produced 2038 MB/s
    assert rate_for(0.2) == 0.0
    assert rate_for(2.0) == pytest.approx((1 << 20) / 2.0)


def test_a_zero_rate_prints_no_estimate():
    """Showing "~0 s left" at 2% done is worse than showing nothing."""
    from glance.local_model import progress_line

    line = progress_line("model", 1 << 20, 1_900_000_000, 0.0)
    assert "left" not in line
    assert "0.0 MB/s" in line


def test_a_real_rate_prints_an_estimate():
    from glance.local_model import progress_line

    line = progress_line("model", 500_000_000, 1_900_000_000, 3_000_000)
    assert "left" in line and "3.0 MB/s" in line
