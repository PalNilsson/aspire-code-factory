from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aspire_cf.api import create_app
from aspire_cf.settings import Settings

TOKEN = "test-token-0123456789abcdefghijklmnopqrstuvwxyz"


@pytest.fixture
def token() -> str:
    return TOKEN


@pytest.fixture
def token_file(tmp_path: Path) -> Path:
    path = tmp_path / "api_token"
    path.write_text(TOKEN + "\n", encoding="utf-8")
    return path


@pytest.fixture
def env(token_file: Path) -> dict[str, str]:
    """A minimal valid environment, isolated from the real one."""
    return {"ACF_API_TOKEN_FILE": str(token_file)}


@pytest.fixture
def settings(env: dict[str, str], tmp_path: Path) -> Settings:
    return Settings.from_env(
        {**env, "ACF_RUNTIME_DIR": str(tmp_path / "run"), "ACF_DATA_DIR": str(tmp_path / "data")}
    )


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    """A client with the app started (lifespan has run)."""
    with TestClient(create_app(settings)) as c:
        yield c


@pytest.fixture
def auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}
