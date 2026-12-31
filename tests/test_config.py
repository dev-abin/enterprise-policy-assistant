"""Configuration precedence and validation without live model calls."""

import pytest
from pydantic import ValidationError

from policy_qa import config


@pytest.fixture(autouse=True)
def isolated_config(monkeypatch, tmp_path):
    for field in config.Settings.model_fields.values():
        monkeypatch.delenv(field.validation_alias, raising=False)
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / ".env")


def test_missing_file_uses_defaults():
    settings = config.load_settings()
    assert settings.model == "qwen3.5:4b"
    assert settings.context_tokens == 4096
    # Other computers can connect only if this is changed on purpose.
    assert settings.bind_address == "127.0.0.1"


def test_root_file_independent_of_cwd_and_precedence(monkeypatch, tmp_path):
    config.ENV_FILE.write_text(
        "POLICY_MODEL=file-model\nPOLICY_CONTEXT_TOKENS=8192\n"
        "POLICY_TEMPERATURE=0.5\nPOLICY_TIMEOUT_SECONDS=60\n",
        encoding="utf-8",
    )
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    settings = config.load_settings()
    assert settings.model == "file-model"
    assert settings.context_tokens == 8192
    assert settings.temperature == 0.5
    assert settings.timeout_seconds == 60
    monkeypatch.setenv("POLICY_MODEL", "environment-model")
    assert config.load_settings().model == "environment-model"
    assert config.load_settings("explicit-model").model == "explicit-model"


@pytest.mark.parametrize(
    "key,value",
    [
        ("POLICY_CONTEXT_TOKENS", "0"),
        ("POLICY_OUTPUT_TOKENS", "invalid"),
        ("POLICY_TEMPERATURE", "-1"),
        ("POLICY_TEMPERATURE", "nan"),
        ("POLICY_TIMEOUT_SECONDS", "0"),
        ("POLICY_VERIFY_ANSWERS", "sometimes"),
        ("POLICY_MODEL", " "),
    ],
)
def test_invalid_configuration_fails_before_inference(monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    with pytest.raises(ValidationError):
        config.load_settings()
