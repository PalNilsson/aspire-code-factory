#!/usr/bin/env bash
# Run examples/hello in Docker sandboxes started from <image> (the factory
# image works: its `acf sandbox fake` is the fake agent). Checks that a task
# completes with a failed run retried, that its replay matches, and that no
# containers or run directories are left behind. Needs network for GitHub
# (intake pins the repository's HEAD).
# Usage: smoke-sandbox.sh <image>
set -euo pipefail
image="${1:?usage: $0 <image>}"
cd "$(dirname "${BASH_SOURCE[0]}")/.."

# Under the repository, which Colima mounts (it does not mount /tmp or /var).
mkdir -p build
work="$(mktemp -d "${PWD}/build/sandbox-smoke.XXXXXX")"
trap 'rm -rf "${work}"' EXIT
export ACF_DATA_DIR="${work}/data"

fail() {
    echo "sandbox smoke test FAILED: $*" >&2
    exit 1
}

acf() { uv run --locked acf "$@"; }
backend=(--backend sandbox-fake --runner docker --image "${image}" --fake "implement=FAIL,ready")

out="$(acf task submit examples/hello --text "Sandbox smoke test" --label trivial "${backend[@]}")" \
    || fail "submit failed: ${out}"
echo "${out}"
summary="$(head -n 1 <<< "${out}")"
task="${summary%% *}"
[[ "${summary}" == *"  done  "* ]] || fail "the task did not finish"
grep -q "run       implement failed" <<< "${out}" || fail "the scripted failure is missing"
grep -q "artifact  report report.md" <<< "${out}" || fail "no report"
echo "ok: task done in sandboxes, failed run retried"

acf task replay "${task}" examples/hello "${backend[@]}" > /dev/null || fail "the replay differs"
echo "ok: replay matches"

[[ -z "$(docker ps -aq --filter label=acf.run)" ]] || fail "sandbox containers left behind"
[[ -z "$(ls -A "${ACF_DATA_DIR}/runs")" ]] || fail "run directories left behind"
echo "ok: no containers or run directories left"
echo "sandbox smoke test passed: ${image}"
