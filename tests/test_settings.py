from pathlib import Path

import pytest

from aspire_cf.settings import ConfigurationError, Settings


def test_defaults(env: dict[str, str], token: str) -> None:
    s = Settings.from_env(env)
    assert (s.host, s.port, s.log_level) == ("127.0.0.1", 8080, "info")
    assert s.extra_ca_dirs == ()
    assert s.api_token.get_secret_value() == token


def test_environment_overrides(env: dict[str, str]) -> None:
    s = Settings.from_env(
        {
            **env,
            "ACF_HOST": "0.0.0.0",
            "ACF_PORT": "9000",
            "ACF_LOG_LEVEL": "warning",
            "ACF_RUNTIME_DIR": "/tmp/x",
            "ACF_EXTRA_CA_DIRS": "/a::/b",
        }
    )
    assert (s.host, s.port, s.log_level, s.runtime_dir) == (
        "0.0.0.0",
        9000,
        "warning",
        Path("/tmp/x"),
    )
    assert s.extra_ca_dirs == (Path("/a"), Path("/b"))


def test_refuses_to_start_without_token() -> None:
    with pytest.raises(ConfigurationError, match="authentication is required"):
        Settings.from_env({})


def test_refuses_token_in_plain_environment_variable(env: dict[str, str], token: str) -> None:
    with pytest.raises(ConfigurationError, match="must be files"):
        Settings.from_env({**env, "ACF_API_TOKEN": token})


def test_refuses_short_token(tmp_path: Path) -> None:
    short = tmp_path / "short"
    short.write_text("too-short", encoding="utf-8")
    with pytest.raises(ConfigurationError, match=r"ACF_API_TOKEN: .*at least 32") as excinfo:
        Settings.from_env({"ACF_API_TOKEN_FILE": str(short)})
    assert "too-short" not in str(excinfo.value)


@pytest.mark.parametrize(
    ("var", "value"),
    [("ACF_PORT", "0"), ("ACF_PORT", "http"), ("ACF_LOG_LEVEL", "verbose")],
)
def test_invalid_values_name_the_variable(env: dict[str, str], var: str, value: str) -> None:
    with pytest.raises(ConfigurationError, match=var):
        Settings.from_env({**env, var: value})


def test_token_not_in_repr(env: dict[str, str], token: str) -> None:
    assert token not in repr(Settings.from_env(env))
