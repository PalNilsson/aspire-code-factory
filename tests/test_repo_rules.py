"""Repository rules that are easy to break by accident.

Pins (docs/frameworks.md: every dependency exactly), container rules
(docs/containers.md) and documentation links (docs branch out from README).
"""

import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILES = sorted((ROOT / "docker").glob("*.Dockerfile"))
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
PYPROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
EXACT_PIN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[^\]]+\])?==[^,;*\s]+$")


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_python_dependencies_pinned_exactly() -> None:
    requirements = (
        PYPROJECT["project"]["dependencies"]
        + [r for group in PYPROJECT["dependency-groups"].values() for r in group]
        + PYPROJECT["build-system"]["requires"]
    )
    loose = [r for r in requirements if not EXACT_PIN.match(r)]
    assert not loose, f"not pinned with ==: {loose}"


def test_image_python_matches_python_version_file() -> None:
    wanted = read(ROOT / ".python-version").strip()
    for dockerfile in DOCKERFILES:
        match = re.search(r"python:(\d+\.\d+\.\d+)-slim-bookworm", read(dockerfile))
        assert match, f"{dockerfile.name}: base image must be python:<x.y.z>-slim-bookworm"
        assert match.group(1) == wanted, f"{dockerfile.name} uses Python {match.group(1)}"


def test_image_uv_matches_required_uv() -> None:
    wanted = PYPROJECT["tool"]["uv"]["required-version"].removeprefix("==")
    for dockerfile in DOCKERFILES:
        assert f"uv=={wanted}" in read(dockerfile), f"{dockerfile.name} must install uv=={wanted}"


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_actions_pinned_by_commit(workflow: Path) -> None:
    uses = re.findall(r"uses:\s*(\S+)", read(workflow))
    assert uses
    unpinned = [u for u in uses if not re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", u)]
    assert not unpinned, f"{workflow.name}: pin actions by commit SHA: {unpinned}"


def test_no_latest_tags() -> None:
    files = [*DOCKERFILES, *WORKFLOWS, ROOT / "compose.yaml", ROOT / "scripts/build-images.sh"]
    offenders = [f.name for f in files if re.search(r":latest\b", read(f))]
    assert not offenders


def test_dockerignore_is_an_allow_list() -> None:
    lines = [ln for ln in read(ROOT / ".dockerignore").splitlines() if ln and ln[0] != "#"]
    assert lines[0] == "**"
    assert ".secrets" not in read(ROOT / ".dockerignore")


def test_images_run_as_non_root_under_tini() -> None:
    for dockerfile in DOCKERFILES:
        text = read(dockerfile)
        users = re.findall(r"^USER\s+(\S+)", text, flags=re.MULTILINE)
        assert users, f"{dockerfile.name}: no USER"
        assert not users[-1].startswith(("0", "root")), f"{dockerfile.name}: runs as root"
        assert 'ENTRYPOINT ["/usr/bin/tini", "--"' in text
        assert "VOLUME" not in text, "declare volumes in Compose/Kubernetes, not the image"


def test_downloads_in_images_are_pinned_by_checksum() -> None:
    for dockerfile in DOCKERFILES:
        text = read(dockerfile).replace("\\\n", " ")
        for line in re.findall(r"^ADD\s.*$", text, flags=re.MULTILINE):
            if "://" in line:
                assert re.search(r"--checksum=sha256:[0-9a-f]{64}\s", line), (
                    f"{dockerfile.name}: download without a SHA-256 checksum: {line[:80]}"
                )


def test_compose_hardening() -> None:
    text = read(ROOT / "compose.yaml")
    for rule in ("read_only: true", "cap_drop: [ALL]", "no-new-privileges:true", "_FILE:"):
        assert rule in text, f"compose.yaml lacks {rule!r}"
    assert "127.0.0.1:" in text, "publish ports on localhost only"


def test_secrets_never_passed_as_plain_environment() -> None:
    text = read(ROOT / "compose.yaml")
    env_names = re.findall(r"^\s+([A-Z][A-Z0-9_]*):", text, flags=re.MULTILINE)
    assert not [n for n in env_names if "TOKEN" in n and not n.endswith("_FILE")]


MARKDOWN = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]


@pytest.mark.parametrize("doc", MARKDOWN, ids=lambda p: p.name)
def test_relative_doc_links_resolve(doc: Path) -> None:
    targets = re.findall(r"\]\(([^)#\s]+)(?:#[^)]*)?\)", read(doc))
    broken = [
        t
        for t in targets
        if not re.match(r"[a-z]+:", t) and not (doc.parent / t).resolve().exists()
    ]
    assert not broken, f"{doc.name}: broken links {broken}"


def test_every_doc_reachable_from_readme() -> None:
    readme = read(ROOT / "README.md")
    missing = [d.name for d in MARKDOWN[1:] if f"docs/{d.name}" not in readme]
    assert not missing, f"not linked from README: {missing}"


def test_flake8_line_length_matches_ruff() -> None:
    match = re.search(r"^max-line-length\s*=\s*(\d+)", read(ROOT / ".flake8"), re.MULTILINE)
    assert match
    assert int(match.group(1)) == PYPROJECT["tool"]["ruff"]["line-length"]


def test_release_runs_the_full_check_first() -> None:
    release = read(ROOT / ".github" / "workflows" / "release.yml")
    assert "run: scripts/check.sh" in release
    assert "needs: check" in release


def test_ci_runs_on_the_default_branch() -> None:
    ci = read(ROOT / ".github" / "workflows" / "ci.yml")
    assert re.search(r"branches: \[[^\]]*\bmaster\b", ci)
