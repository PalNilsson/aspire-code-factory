#!/usr/bin/env bash
# Start an image the way production runs it and check the basics:
# arbitrary UID, read-only root filesystem, no capabilities, secret as a file,
# fail-closed authentication and store, /healthz and /readyz.
# Usage: smoke-image.sh <image>
set -euo pipefail
image="${1:?usage: $0 <image>}"
name="acf-smoke-$$"
volume="acf-smoke-secrets-$$"
data="acf-smoke-data-$$"
token="$(openssl rand -hex 32)"

cleanup() {
    docker rm -f "${name}" "${name}-nodata" > /dev/null 2>&1 || true
    docker volume rm -f "${volume}" "${data}" > /dev/null 2>&1 || true
}
trap cleanup EXIT

fail() {
    echo "smoke test FAILED: $*" >&2
    docker logs "${name}" >&2 2> /dev/null || true
    exit 1
}

hardening=(--read-only --tmpfs "/tmp:size=16m,mode=1777" --cap-drop ALL
    --security-opt no-new-privileges:true --user 12345:0)

# 1. Without a token the service must refuse to start.
if docker run --rm "${hardening[@]}" "${image}" > /dev/null 2>&1; then
    fail "service started without an API token"
fi
echo "ok: refuses to start without a token"

# 2. Put the token in a volume (works on any host, including Colima on a Mac).
docker volume create "${volume}" > /dev/null
printf '%s\n' "${token}" | docker run --rm -i --user 0 -v "${volume}:/s" \
    --entrypoint sh "${image}" -c 'cat > /s/api_token && chmod 0444 /s/api_token'

# 3. Without a writable /data (the root filesystem is read-only) it must refuse too.
docker run -d --name "${name}-nodata" "${hardening[@]}" \
    -v "${volume}:/run/secrets/aspire:ro" \
    -e ACF_API_TOKEN_FILE=/run/secrets/aspire/api_token "${image}" > /dev/null
for _ in $(seq 1 20); do
    [[ "$(docker inspect -f '{{.State.Running}}' "${name}-nodata")" == false ]] && break
    sleep 1
done
[[ "$(docker inspect -f '{{.State.Running}} {{.State.ExitCode}}' "${name}-nodata")" == "false 2" ]] \
    || fail "service started without a writable /data"
echo "ok: refuses to start without a writable data volume"

# 4. With token and data volume it must serve. A new named volume takes the
# image's /data ownership (group 0), so the arbitrary UID can write to it.
docker volume create "${data}" > /dev/null
docker run -d --name "${name}" "${hardening[@]}" \
    -v "${volume}:/run/secrets/aspire:ro" \
    -v "${data}:/data" \
    -e ACF_API_TOKEN_FILE=/run/secrets/aspire/api_token \
    -p 127.0.0.1::8080 "${image}" > /dev/null
port="$(docker port "${name}" 8080/tcp | head -n 1 | sed 's/.*://')"
base="http://127.0.0.1:${port}"

for _ in $(seq 1 30); do
    if curl -fsS "${base}/readyz" > /dev/null 2>&1; then break; fi
    sleep 1
done

code() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
[[ "$(code "${base}/healthz")" == 200 ]] || fail "/healthz"
[[ "$(code "${base}/readyz")" == 200 ]] || fail "/readyz"
[[ "$(code "${base}/api/v1/version")" == 401 ]] || fail "API answered without a token"
[[ "$(code -H "Authorization: Bearer ${token}" "${base}/api/v1/version")" == 200 ]] \
    || fail "API refused the valid token"
echo "ok: probes answer, API requires the token"
echo "smoke test passed: ${image}"
