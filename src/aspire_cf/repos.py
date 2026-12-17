"""Repositories: pin a commit at intake, check it out for each sandbox run.

Intake records the commit each repository's ``HEAD`` points to, so a task
and its replays see the same code. Each run gets its own clone at that
commit, made from a local mirror (``<data>/repos/<id>.git``) that is fetched
only when the commit is missing. Clones have no remote: the factory, not the
sandbox, talks to GitHub (D11, D28).
"""

import os
import re
import shutil
from pathlib import Path

from aspire_cf import proc

SHA = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")


class RepoError(RuntimeError):
    """A repository cannot be resolved or checked out."""


def _git(*args: str, cwd: Path | None = None, timeout: float = 600) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    try:
        return proc.run(["git", *args], env=env, cwd=cwd, timeout=timeout)
    except proc.CommandError as exc:
        raise RepoError(str(exc)) from None


def resolve_head(url: str) -> str:
    """The commit ``HEAD`` points to in the repository at ``url``."""
    out = _git("ls-remote", "--", url, "HEAD", timeout=120)
    sha = out.split()[0] if out.split() else ""
    if not SHA.match(sha):
        raise RepoError(f"{url}: no HEAD commit found")
    return sha


class RepoCache:
    def __init__(self, root: Path) -> None:
        self.root = root

    def mirror(self, repo_id: str, url: str) -> Path:
        """The local mirror of ``url``, created on first use."""
        path = self.root / f"{repo_id}.git"
        if path.exists():
            origin = _git("config", "--get", "remote.origin.url", cwd=path).strip()
            if origin != url:  # the factory now points this id elsewhere
                shutil.rmtree(path)
        if not path.exists():
            self.root.mkdir(parents=True, exist_ok=True)
            _git("clone", "--mirror", "--quiet", "--", url, str(path))
        return path

    def checkout(self, repo_id: str, url: str, sha: str, dest: Path) -> None:
        """Make ``dest`` a clone of ``url`` at ``sha``, detached and without a remote."""
        if not SHA.match(sha):
            raise RepoError(f"{repo_id}: {sha[:80]!r} is not a commit id")
        mirror = self.mirror(repo_id, url)
        if not self._has(mirror, sha):
            _git("remote", "update", "--prune", cwd=mirror)
            if not self._has(mirror, sha):
                raise RepoError(f"{repo_id}: commit {sha} is not in {url}")
        _git("clone", "--quiet", "--no-checkout", "--", str(mirror), str(dest))
        _git("checkout", "--quiet", "--detach", sha, cwd=dest)
        _git("remote", "remove", "origin", cwd=dest)

    @staticmethod
    def _has(mirror: Path, sha: str) -> bool:
        try:
            _git("cat-file", "-e", f"{sha}^{{commit}}", cwd=mirror)
        except RepoError:
            return False
        return True
