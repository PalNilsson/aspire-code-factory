"""Service settings, read from ``ACF_*`` environment variables.

Plain configuration comes from environment variables; secrets come only from
files, through :func:`aspire_cf.secrets.read_secret`. Construction fails if
anything required is missing, so the service never starts half-configured
(authentication is on by default and cannot be switched off).
"""

import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator

from aspire_cf.secrets import SecretError, read_secret

ENV_PREFIX = "ACF_"
MIN_TOKEN_LENGTH = 32

LogLevel = Literal["debug", "info", "warning", "error"]


DEFAULT_DATA_DIR = Path("data")


class ConfigurationError(RuntimeError):
    """The environment does not describe a valid configuration."""


def data_dir_from_env(environ: Mapping[str, str] | None = None) -> Path:
    """ACF_DATA_DIR alone, for commands that need the store but not the API token."""
    env = os.environ if environ is None else environ
    return Path(env.get(ENV_PREFIX + "DATA_DIR") or DEFAULT_DATA_DIR)


class Settings(BaseModel):
    """Everything the factory service needs to start."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str = Field(default="127.0.0.1", description="Address to listen on (ACF_HOST)")
    port: int = Field(default=8080, ge=1, le=65535, description="Port (ACF_PORT)")
    log_level: LogLevel = Field(default="info", description="ACF_LOG_LEVEL")
    runtime_dir: Path = Field(
        default=Path(tempfile.gettempdir()) / "aspire-cf",
        description="Writable scratch directory, e.g. for the CA bundle (ACF_RUNTIME_DIR)",
    )
    data_dir: Path = Field(
        default=DEFAULT_DATA_DIR,
        description="Database and artifacts; a volume in containers (ACF_DATA_DIR)",
    )
    extra_ca_dirs: tuple[Path, ...] = Field(
        default=(),
        description="Directories of extra CA certificates, ':'-separated (ACF_EXTRA_CA_DIRS)",
    )
    api_token: SecretStr = Field(description="API bearer token, from the file ACF_API_TOKEN_FILE")

    @field_validator("api_token")
    @classmethod
    def _token_long_enough(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < MIN_TOKEN_LENGTH:
            raise ValueError(f"must be at least {MIN_TOKEN_LENGTH} characters")
        return value

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Self:
        """Build settings from the environment, or raise :class:`ConfigurationError`."""
        env = os.environ if environ is None else environ
        values: dict[str, object] = {}
        for name in ("host", "port", "log_level", "runtime_dir", "data_dir"):
            raw = env.get(ENV_PREFIX + name.upper())
            if raw:
                values[name] = raw
        raw_dirs = env.get(ENV_PREFIX + "EXTRA_CA_DIRS", "")
        values["extra_ca_dirs"] = tuple(Path(p) for p in raw_dirs.split(":") if p)

        try:
            values["api_token"] = read_secret(ENV_PREFIX + "API_TOKEN", env)
        except SecretError as exc:
            raise ConfigurationError(f"API authentication is required: {exc}") from None

        try:
            return cls.model_validate(values)
        except ValidationError as exc:
            problems = "; ".join(
                f"{ENV_PREFIX}{'.'.join(map(str, e['loc'])).upper()}: {e['msg']}"
                for e in exc.errors()
            )
            raise ConfigurationError(problems) from None
