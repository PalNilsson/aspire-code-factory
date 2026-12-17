"""The build scripts, run against a fake ``docker`` in a throw-away git repo."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

FAKE_DOCKER = """#!/usr/bin/env bash
echo "$*" >> "$FAKE_DOCKER_LOG"
case "$1" in
  version) echo "linux/amd64" ;;
  image) echo 123456 ;;
  run) printf '%b' "$FAKE_IMAGE_ENV" ;;
esac
"""

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


@pytest.fixture
def fake_env(tmp_path: Path) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(FAKE_DOCKER, encoding="utf-8")
    docker.chmod(0o755)
    return {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "FAKE_DOCKER_LOG": str(tmp_path / "docker.log"),
        "FAKE_IMAGE_ENV": "PATH=/usr/bin\\nHOME=/home/aspire\\n",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    }


@pytest.fixture
def repo(tmp_path: Path, fake_env: dict[str, str]) -> Path:
    repo = tmp_path / "repo"
    shutil.copytree(ROOT / "scripts", repo / "scripts")
    shutil.copy(ROOT / "pyproject.toml", repo)
    (repo / ".gitignore").write_text("build/\n", encoding="utf-8")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(repo)]
    subprocess.run(["git", "init", "-q", str(repo)], check=True, env=fake_env)
    subprocess.run([*git, "add", "-A"], check=True, env=fake_env)
    subprocess.run([*git, "commit", "-qm", "init"], check=True, env=fake_env)
    return repo


def run(script: Path, *args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(script), *args], cwd=script.parent.parent, env=env, capture_output=True, text=True
    )


def head(repo: Path, env: dict[str, str]) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    ).stdout.strip()


def test_build_tags_version_and_commit(repo: Path, fake_env: dict[str, str]) -> None:
    result = run(repo / "scripts/build-images.sh", env=fake_env)
    assert result.returncode == 0, result.stderr
    commit = head(repo, fake_env)
    image = f"ghcr.io/palnilsson/aspire-factory:0.1.0.dev0-{commit[:12]}"
    assert result.stdout.strip().splitlines()[-1] == image
    log = Path(fake_env["FAKE_DOCKER_LOG"]).read_text(encoding="utf-8")
    assert "buildx build" in log
    assert "--platform linux/amd64 --load" in log
    assert f"ACF_COMMIT={commit}" in log
    assert (repo / "build/last-image").read_text(encoding="utf-8").strip() == image


def test_build_refuses_dirty_tree(repo: Path, fake_env: dict[str, str]) -> None:
    (repo / "untracked.txt").write_text("x", encoding="utf-8")
    result = run(repo / "scripts/build-images.sh", env=fake_env)
    assert result.returncode == 1
    assert "not clean" in result.stderr
    assert not Path(fake_env["FAKE_DOCKER_LOG"]).exists(), "docker must not be called"


def test_push_checks_natively_before_pushing_both_platforms(
    repo: Path, fake_env: dict[str, str]
) -> None:
    result = run(repo / "scripts/build-images.sh", "--push", env=fake_env)
    assert result.returncode == 0, result.stderr
    builds = [
        line
        for line in Path(fake_env["FAKE_DOCKER_LOG"]).read_text(encoding="utf-8").splitlines()
        if line.startswith("buildx build")
    ]
    assert len(builds) == 2
    assert "--load" in builds[0]
    assert "--platform linux/amd64,linux/arm64 --push" in builds[1]


def test_push_stops_when_env_check_fails(repo: Path, fake_env: dict[str, str]) -> None:
    env = {**fake_env, "FAKE_IMAGE_ENV": "PATH=/usr/bin\\nGITHUB_TOKEN=ghp_leaked\\n"}
    result = run(repo / "scripts/build-images.sh", "--push", env=env)
    assert result.returncode == 1
    assert "GITHUB_TOKEN" in result.stderr
    assert "ghp_leaked" not in result.stderr + result.stdout
    assert "--push" not in Path(env["FAKE_DOCKER_LOG"]).read_text(encoding="utf-8")


def test_build_rejects_unknown_mode(repo: Path, fake_env: dict[str, str]) -> None:
    assert run(repo / "scripts/build-images.sh", "--latest", env=fake_env).returncode == 64


def test_env_check_allows_file_variables(repo: Path, fake_env: dict[str, str]) -> None:
    env = {**fake_env, "FAKE_IMAGE_ENV": "ACF_API_TOKEN_FILE=/run/secrets/aspire/t\\n"}
    result = run(repo / "scripts/check-image-env.sh", "img", env=env)
    assert result.returncode == 0, result.stderr
