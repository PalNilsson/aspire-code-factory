import os
import shutil
import subprocess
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


def git(*args: str, cwd: Path) -> str:
    env = {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.org",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.org",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(cwd),
    }
    done = subprocess.run(
        ["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    """A local repository with one commit."""
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    repo = tmp_path / "repo"
    repo.mkdir()
    git("init", "-q", "-b", "main", cwd=repo)
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    git("add", ".", cwd=repo)
    git("commit", "-q", "-m", "first", cwd=repo)
    return repo


@pytest.fixture
def local_hello(tmp_path: Path, git_repo: Path) -> Path:
    """examples/hello, working on the local repository instead of GitHub."""
    root = tmp_path / "hello"
    shutil.copytree(Path(__file__).resolve().parents[1] / "examples" / "hello", root)
    config = root / "factory.yaml"
    text = config.read_text(encoding="utf-8")
    url = "https://github.com/PalNilsson/aspire-code-factory"
    assert url in text
    config.write_text(text.replace(url, git_repo.as_uri()), encoding="utf-8")
    return root


@pytest.fixture
def run_git() -> Callable[..., str]:
    """``run_git(*args, cwd=repo)``: git with a fixed identity and no global config."""
    return git
