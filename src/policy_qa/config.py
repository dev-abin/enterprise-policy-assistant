"""Read repository-local configuration without overriding process environment."""

import os
from pathlib import Path

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = ROOT / ".env"


class Settings(BaseModel):
    """Validated model, monitoring, cache, API, sign-in, and upload settings."""

    model_config = ConfigDict(
        extra="ignore", str_strip_whitespace=True, allow_inf_nan=False
    )

    model: str = Field("qwen3.5:4b", min_length=1, validation_alias="POLICY_MODEL")
    host: str = Field(
        "http://127.0.0.1:11434", min_length=1, validation_alias="OLLAMA_HOST"
    )
    context_tokens: int = Field(4096, gt=0, validation_alias="POLICY_CONTEXT_TOKENS")
    output_tokens: int = Field(700, gt=0, validation_alias="POLICY_OUTPUT_TOKENS")
    temperature: float = Field(0, ge=0, validation_alias="POLICY_TEMPERATURE")
    seed: int = Field(42, validation_alias="POLICY_SEED")
    keep_alive: str = Field("10m", min_length=1, validation_alias="POLICY_KEEP_ALIVE")
    timeout_seconds: float = Field(180, gt=0, validation_alias="POLICY_TIMEOUT_SECONDS")
    # Let a third agent check every draft against the policy before it is shown.
    verify_answers: bool = Field(False, validation_alias="POLICY_VERIFY_ANSWERS")
    # Who can connect to the API and the metrics: only this computer by default.
    bind_address: str = Field(
        "127.0.0.1", min_length=1, validation_alias="POLICY_BIND_ADDRESS"
    )
    metrics_enabled: bool = Field(False, validation_alias="POLICY_METRICS_ENABLED")
    metrics_port: int = Field(
        8000, ge=1, le=65535, validation_alias="POLICY_METRICS_PORT"
    )
    tracing_enabled: bool = Field(False, validation_alias="POLICY_TRACING_ENABLED")
    tracing_endpoint: str = Field(
        "http://127.0.0.1:4317",
        min_length=1,
        validation_alias="POLICY_TRACING_ENDPOINT",
    )
    logs_enabled: bool = Field(False, validation_alias="POLICY_LOGS_ENABLED")
    logs_endpoint: str = Field(
        "http://127.0.0.1:3100/otlp/v1/logs",
        min_length=1,
        validation_alias="POLICY_LOGS_ENDPOINT",
    )
    cache_enabled: bool = Field(False, validation_alias="POLICY_CACHE_ENABLED")
    cache_ttl_seconds: int = Field(
        3600, gt=0, validation_alias="POLICY_CACHE_TTL_SECONDS"
    )
    redis_url: str = Field(
        "redis://127.0.0.1:6379/0", min_length=1, validation_alias="POLICY_REDIS_URL"
    )
    api_port: int = Field(8080, ge=1, le=65535, validation_alias="POLICY_API_PORT")
    api_max_active: int = Field(1, gt=0, validation_alias="POLICY_API_MAX_ACTIVE")
    api_max_waiting: int = Field(2, ge=0, validation_alias="POLICY_API_MAX_WAITING")
    api_wait_seconds: float = Field(
        30, gt=0, validation_alias="POLICY_API_WAIT_SECONDS"
    )
    auth_secret: SecretStr = Field(SecretStr(""), validation_alias="POLICY_AUTH_SECRET")
    token_minutes: int = Field(30, gt=0, validation_alias="POLICY_TOKEN_MINUTES")
    users_file: Path = Field(
        Path("users.json"), validate_default=True, validation_alias="POLICY_USERS_FILE"
    )

    uploads_enabled: bool = Field(False, validation_alias="POLICY_UPLOADS_ENABLED")
    uploads_file: Path = Field(
        Path("uploads.sqlite3"),
        validate_default=True,
        validation_alias="POLICY_UPLOADS_FILE",
    )
    queue_url: str = Field(
        "amqp://guest:guest@127.0.0.1:5672//",
        min_length=1,
        validation_alias="POLICY_QUEUE_URL",
    )
    worker_metrics_port: int = Field(
        8002, ge=1, le=65535, validation_alias="POLICY_WORKER_METRICS_PORT"
    )

    @field_validator("users_file", "uploads_file")
    @classmethod
    def from_repository_root(cls, path):
        """Find a relative path wherever the program was started."""
        return ROOT / path


def load_settings(model=None, env_file=None):
    """Resolve explicit model > process environment > root .env > defaults."""
    values = {
        **dotenv_values(env_file if env_file is not None else ENV_FILE),
        **os.environ,
    }
    if model is not None:
        values["POLICY_MODEL"] = model
    return Settings.model_validate(values)
