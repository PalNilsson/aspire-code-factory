#!/usr/bin/env bash
# Fail if an image's environment looks like it carries a secret
# (docs/containers.md: "Check every image with docker run --rm <image> env").
# Prints variable names only, never values. Usage: check-image-env.sh <image>
set -euo pipefail
image="${1:?usage: $0 <image>}"

names="$(docker run --rm --entrypoint env "${image}" | cut -d= -f1)"
suspect="$(grep -Ei '(TOKEN|SECRET|PASSW|API_?KEY|PRIVATE|CREDENTIAL|AUTH)' <<< "${names}" \
    | grep -Ev '_FILE$' || true)"

if [[ -n "${suspect}" ]]; then
    echo "image ${image} has suspicious environment variables:" >&2
    while IFS= read -r n; do echo "  ${n}" >&2; done <<< "${suspect}"
    exit 1
fi
echo "image env check passed: ${image}"
