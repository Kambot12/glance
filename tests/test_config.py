"""Config validation, including the no-secrets-in-config rule."""
import pytest
import yaml

from glance.config import AppConfig, ConfigError, ProviderConfig, load_config

MINIMAL = {
    "modes": [
        {"name": "summarize", "hotkey": "<cmd>+<shift>+1", "system_prompt": "do it"}
    ]
}


def test_minimal_config_gets_sane_defaults():
    cfg = AppConfig.model_validate(MINIMAL)
    assert cfg.provider.base_url.startswith("http://127.0.0.1:11434")
    assert cfg.server.lan is False
    assert cfg.capture.jpeg_quality == 70
    assert cfg.privacy.fail_closed_on_unknown_title is True


def test_shipped_example_config_is_valid():
    cfg = load_config("config.example.yaml")
    assert [m.name for m in cfg.modes] == [
        "summarize", "solve", "explain_code", "analyze_dashboard",
    ]
    assert cfg.provider.api_key_env is None  # no secret, not even a name, by default


def test_at_least_one_mode_required():
    with pytest.raises(Exception):
        AppConfig.model_validate({"modes": []})


def test_duplicate_mode_names_rejected():
    raw = {"modes": [dict(MINIMAL["modes"][0]), dict(MINIMAL["modes"][0])]}
    raw["modes"][1]["hotkey"] = "<cmd>+<shift>+2"
    with pytest.raises(Exception, match="duplicate mode names"):
        AppConfig.model_validate(raw)


def test_hotkey_bound_twice_rejected():
    raw = {
        "modes": [
            {"name": "a", "hotkey": "<cmd>+<shift>+1", "system_prompt": "x"},
            {"name": "b", "hotkey": "<cmd>+<shift>+1", "system_prompt": "y"},
        ]
    }
    with pytest.raises(Exception, match="bound more than once"):
        AppConfig.model_validate(raw)


def test_pause_hotkey_cannot_collide_with_a_mode():
    raw = {"modes": [dict(MINIMAL["modes"][0])], "pause_hotkey": "<cmd>+<shift>+1"}
    with pytest.raises(Exception, match="bound more than once"):
        AppConfig.model_validate(raw)


@pytest.mark.parametrize("bad", ["cmd+1", "<cmd>+", "", "<cmd> + 1"])
def test_malformed_hotkey_rejected(bad):
    raw = {"modes": [{"name": "a", "hotkey": bad, "system_prompt": "x"}]}
    with pytest.raises(Exception):
        AppConfig.model_validate(raw)


def test_unknown_key_rejected_rather_than_ignored():
    raw = dict(MINIMAL, capture={"jpeg_qualty": 70})  # typo
    with pytest.raises(Exception):
        AppConfig.model_validate(raw)


# -- the secrets rule --------------------------------------------------------

def test_api_key_env_accepts_an_env_var_name():
    assert ProviderConfig(api_key_env="OPENAI_API_KEY").api_key_env == "OPENAI_API_KEY"


@pytest.mark.parametrize(
    "literal",
    ["sk-abc123def456", "AIzaSyFAKEfakefake", "my-secret-key", "openai_api_key"],
)
def test_a_pasted_secret_is_rejected(literal):
    """config.yaml must hold env var NAMES, never values."""
    with pytest.raises(Exception, match="environment variable NAME"):
        ProviderConfig(api_key_env=literal)


def test_resolve_key_reads_the_environment(monkeypatch):
    monkeypatch.setenv("GLANCE_TEST_KEY", "s3cret")
    assert ProviderConfig(api_key_env="GLANCE_TEST_KEY").resolve_key() == "s3cret"


def test_resolve_key_explains_a_missing_variable(monkeypatch):
    monkeypatch.delenv("GLANCE_ABSENT_KEY", raising=False)
    with pytest.raises(RuntimeError, match="not set"):
        ProviderConfig(api_key_env="GLANCE_ABSENT_KEY").resolve_key()


def test_no_key_needed_for_local_ollama():
    assert ProviderConfig().resolve_key() == "not-needed"


# -- loading -----------------------------------------------------------------

def test_missing_file_gives_a_clear_error(tmp_path):
    with pytest.raises(ConfigError, match="no config at"):
        load_config(tmp_path / "nope.yaml")


def test_invalid_yaml_gives_a_clear_error(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("modes: [: :\n")
    with pytest.raises(ConfigError, match="not valid YAML"):
        load_config(p)


def test_validation_error_names_the_file(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text(yaml.safe_dump({"modes": []}))
    with pytest.raises(ConfigError, match="failed validation"):
        load_config(p)


# ------------------------------------------------------------- hud config --
def test_hud_opacity_must_not_exceed_its_active_value():
    """Otherwise the panel would fade exactly when it is pointed at."""
    import pytest

    from glance.config import HudConfig

    with pytest.raises(Exception, match="would fade when pointed at"):
        HudConfig(opacity=0.9, opacity_active=0.2)


def test_hud_toggle_hotkey_is_validated():
    import pytest

    from glance.config import HudConfig

    with pytest.raises(Exception, match="not a pynput hotkey"):
        HudConfig(toggle_hotkey="cmd shift backslash")


def test_panel_toggle_cannot_collide_with_a_mode_hotkey():
    """All four hotkey families share one namespace."""
    import pytest

    from glance.config import AppConfig, HudConfig, ModeConfig

    with pytest.raises(Exception, match="bound more than once"):
        AppConfig(
            modes=[ModeConfig(name="summarize", hotkey="<cmd>+<shift>+1",
                              system_prompt="s")],
            hud=HudConfig(toggle_hotkey="<cmd>+<shift>+1"),
        )


def test_hide_from_screen_recording_defaults_on():
    from glance.config import HudConfig

    assert HudConfig().hide_from_screen_recording is True


def test_hide_from_screen_recording_can_be_turned_off():
    from glance.config import HudConfig

    assert HudConfig(hide_from_screen_recording=False).hide_from_screen_recording is False


# --------------------------------------------------- platform hotkeys ---
@pytest.mark.parametrize(
    "written,on_windows",
    [
        ("<cmd>+<shift>+1", "<ctrl>+<alt>+1"),
        ("<cmd>+<shift>+9", "<ctrl>+<alt>+9"),
        ("<cmd>+g", "<ctrl>+g"),
        ("<ctrl>+<shift>+1", "<ctrl>+<shift>+1"),  # no <cmd>: left as written
    ],
)
def test_mac_hotkeys_mean_ctrl_alt_on_windows(written, on_windows, monkeypatch):
    """Win+Shift+<n> belongs to the Windows shell, so <cmd> is translated."""
    monkeypatch.setattr("glance.config.IS_WINDOWS", True)
    raw = {"modes": [dict(MINIMAL["modes"][0], hotkey=written)]}
    assert AppConfig.model_validate(raw).modes[0].hotkey == on_windows


def test_default_hotkeys_are_translated_too(monkeypatch):
    monkeypatch.setattr("glance.config.IS_WINDOWS", True)
    cfg = AppConfig.model_validate(MINIMAL)
    assert cfg.pause_hotkey == "<ctrl>+<alt>+0"
    assert cfg.hud.toggle_hotkey == "<ctrl>+<alt>+."


def test_hotkeys_are_untouched_on_macos(monkeypatch):
    monkeypatch.setattr("glance.config.IS_WINDOWS", False)
    cfg = load_config("config.example.yaml")
    assert cfg.modes[0].hotkey == "<cmd>+<shift>+1"
    assert cfg.pause_hotkey == "<cmd>+<shift>+0"


def test_example_config_has_no_shell_reserved_hotkeys_on_windows(monkeypatch):
    monkeypatch.setattr("glance.config.IS_WINDOWS", True)
    cfg = load_config("config.example.yaml")
    keys = [m.hotkey for m in cfg.modes] + [cfg.pause_hotkey, cfg.hud.toggle_hotkey]
    assert not [k for k in keys if "<cmd>" in k]


def test_click_through_hotkey_defaults_and_cannot_collide(monkeypatch):
    monkeypatch.setattr("glance.config.IS_WINDOWS", True)
    assert AppConfig.model_validate(MINIMAL).hud.clickthrough_hotkey == "<ctrl>+<alt>+,"
    raw = dict(MINIMAL, hud={"clickthrough_hotkey": "<cmd>+<shift>+."})  # = panel toggle
    with pytest.raises(Exception, match="hotkey bound more than once"):
        AppConfig.model_validate(raw)
