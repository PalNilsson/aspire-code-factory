from collections.abc import Callable
from pathlib import Path

import pytest

from aspire_cf.repos import RepoCache, RepoError, resolve_head

Git = Callable[..., str]


def commit(run_git: Git, repo: Path, name: str) -> str:
    (repo / name).write_text(name + "\n", encoding="utf-8")
    run_git("add", ".", cwd=repo)
    run_git("commit", "-q", "-m", name, cwd=repo)
    return run_git("rev-parse", "HEAD", cwd=repo)


def test_resolve_head(git_repo: Path, run_git: Git) -> None:
    assert resolve_head(git_repo.as_uri()) == run_git("rev-parse", "HEAD", cwd=git_repo)


def test_resolve_head_of_a_missing_repository(tmp_path: Path) -> None:
    with pytest.raises(RepoError):
        resolve_head((tmp_path / "missing").as_uri())


def test_checkout_at_a_commit(git_repo: Path, run_git: Git, tmp_path: Path) -> None:
    first = run_git("rev-parse", "HEAD", cwd=git_repo)
    cache = RepoCache(tmp_path / "repos")
    dest = tmp_path / "work"
    cache.checkout("app", git_repo.as_uri(), first, dest)
    assert (dest / "README.md").read_text(encoding="utf-8") == "hello\n"
    assert run_git("rev-parse", "HEAD", cwd=dest) == first
    assert run_git("remote", cwd=dest) == ""  # no way back to the origin
    assert (tmp_path / "repos" / "app.git").is_dir()


def test_new_commit_is_fetched_into_the_mirror(
    git_repo: Path, run_git: Git, tmp_path: Path
) -> None:
    cache = RepoCache(tmp_path / "repos")
    first = run_git("rev-parse", "HEAD", cwd=git_repo)
    cache.checkout("app", git_repo.as_uri(), first, tmp_path / "one")
    second = commit(run_git, git_repo, "second.txt")
    cache.checkout("app", git_repo.as_uri(), second, tmp_path / "two")
    assert (tmp_path / "two" / "second.txt").exists()
    assert not (tmp_path / "one" / "second.txt").exists()


def test_unknown_commit_and_bad_sha(git_repo: Path, tmp_path: Path) -> None:
    cache = RepoCache(tmp_path / "repos")
    with pytest.raises(RepoError, match="is not in"):
        cache.checkout("app", git_repo.as_uri(), "0" * 40, tmp_path / "x")
    with pytest.raises(RepoError, match="not a commit id"):
        cache.checkout("app", git_repo.as_uri(), "HEAD", tmp_path / "y")


def test_mirror_follows_a_changed_url(git_repo: Path, run_git: Git, tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    run_git("init", "-q", "-b", "main", cwd=other)
    sha = commit(run_git, other, "other.txt")
    cache = RepoCache(tmp_path / "repos")
    cache.mirror("app", git_repo.as_uri())
    cache.checkout("app", other.as_uri(), sha, tmp_path / "work")
    assert (tmp_path / "work" / "other.txt").exists()
