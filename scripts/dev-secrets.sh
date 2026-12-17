#!/usr/bin/env bash
# Create development secrets for Docker Compose in .secrets/ (git-ignored).
# Existing files are kept. The files are world-readable so that the container's
# arbitrary UID can read them through the bind mount; they are development
# credentials for a service that listens on 127.0.0.1 only.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

mkdir -p .secrets
chmod 0755 .secrets
if [[ ! -s .secrets/api_token ]]; then
    (umask 022 && openssl rand -hex 32 > .secrets/api_token)
    echo "created .secrets/api_token"
else
    echo ".secrets/api_token exists; kept"
fi
