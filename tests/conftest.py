from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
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


@pytest.fixture
def loop_config() -> dict[str, Any]:
    """A factory without router: implement ⇄ review → deliver, with tight limits."""
    return {
        "schemaVersion": "acf/v0",
        "id": "loop",
        "repositories": [{"id": "repo", "url": "https://example.org/repo"}],
        "models": {
            "profiles": {
                "builder": {
                    "provider": "anthropic",
                    "model": "m1",
                    "family": "one",
                    "dataPolicy": "external",
                },
                "checker": {
                    "provider": "anthropic",
                    "model": "m2",
                    "family": "two",
                    "dataPolicy": "external",
                },
            }
        },
        "defaults": {
            "budget": {"maxCostUsd": 1, "maxWallMinutes": 10},
            "limits": {"maxRunsPerStage": 3},
        },
        "blueprint": {
            "start": "implement",
            "stages": {
                "implement": {
                    "worker": "builder",
                    "model": "builder",
                    "prompt": "stages/implement.md",
                    "outcomes": {"ready": "Done.", "blocked": "Stuck."},
                    "transitions": {"ready": "review", "blocked": "needs_human"},
                },
                "review": {
                    "worker": "reviewer",
                    "model": "checker",
                    "prompt": "stages/review.md",
                    "independence": {"differentFamilyFrom": ["implement"]},
                    "maxRuns": 2,
                    "outcomes": {"approve": "Good.", "changes_required": "Fix it."},
                    "transitions": {"approve": "deliver", "changes_required": "implement"},
                },
                "deliver": {
                    "worker": "reporter",
                    "model": "checker",
                    "prompt": "stages/deliver.md",
                    "deliverable": ["report"],
                    "outcomes": {"delivered": "Report written.", "blocked": "Stuck."},
                    "transitions": {"delivered": "done", "blocked": "needs_human"},
                },
            },
        },
    }


@pytest.fixture
def write_factory(tmp_path: Path) -> Callable[[dict[str, Any]], Path]:
    """Write a factory directory for a config, with placeholder workers and prompts."""
    count = 0

    def write(config: dict[str, Any]) -> Path:
        nonlocal count
        count += 1
        root = tmp_path / f"factory-{count}"
        (root / "workers").mkdir(parents=True)
        (root / "factory.yaml").write_text(
            yaml.safe_dump(config, sort_keys=False), encoding="utf-8"
        )
        for stage in config["blueprint"]["stages"].values():
            worker = root / "workers" / f"{stage['worker']}.md"
            worker.write_text("---\nbackend: direct-model\n---\nRole.\n", encoding="utf-8")
            prompt = root / stage["prompt"]
            prompt.parent.mkdir(parents=True, exist_ok=True)
            prompt.write_text(f"Prompt for {stage['worker']}.\n", encoding="utf-8")
        return root

    return write
