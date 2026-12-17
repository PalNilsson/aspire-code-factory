#!/usr/bin/env bash
# The one quality gate. CI runs exactly this script; run it before pushing.
# Type checks: mypy and pyright, both strict (pyright also runs in pre-commit).
# Requires only uv (the version pinned in pyproject.toml); uv provides the
# pinned Python (.python-version) and every tool from uv.lock.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

step() {
    echo "==> $*"
    "$@"
}

step uv sync --locked
step uv run --locked ruff format --check .
step uv run --locked ruff check .
step uv run --locked mypy
step uv run --locked pyright
step uv run --locked shellcheck scripts/*.sh
step uv run --locked pytest "$@"
echo "==> all checks passed"
