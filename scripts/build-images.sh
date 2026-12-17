#!/usr/bin/env bash
# Build the factory image. The only supported way to build images.
#
#   scripts/build-images.sh [--load]   native platform, loaded into the local engine (default)
#   scripts/build-images.sh --all      both platforms, kept in the build cache
#   scripts/build-images.sh --push     both platforms, pushed to ghcr.io
#
# Platforms are fixed (amd64 for the cluster, arm64 for the Mac). The tag is
# <version>-<commit>; never `latest`. A dirty working tree is refused.
# --push first builds natively and runs the image checks, and pushes only if
# they pass. Environment: ACF_IMAGE_OWNER (default palnilsson).
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

readonly PLATFORMS="linux/amd64,linux/arm64"
readonly REGISTRY="ghcr.io"
OWNER="${ACF_IMAGE_OWNER:-palnilsson}"
OWNER="$(printf '%s' "${OWNER}" | tr '[:upper:]' '[:lower:]')"

mode="${1:---load}"
case "${mode}" in
    --load | --all | --push) ;;
    *)
        echo "usage: $0 [--load|--all|--push]" >&2
        exit 64
        ;;
esac

if [[ -n "$(git status --porcelain)" ]]; then
    echo "refusing to build: the working tree is not clean" >&2
    git status --short >&2
    exit 1
fi

version="$(sed -n 's/^version = "\(.*\)"$/\1/p' pyproject.toml | head -n 1)"
[[ -n "${version}" ]] || { echo "cannot read version from pyproject.toml" >&2; exit 1; }
commit="$(git rev-parse HEAD)"
tag="${version}-${commit:0:12}"
image="${REGISTRY}/${OWNER}/aspire-factory:${tag}"

native="$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}')"
if [[ ",${PLATFORMS}," != *",${native},"* ]]; then
    echo "native platform ${native} is not one of ${PLATFORMS}" >&2
    exit 1
fi

mkdir -p build
build() {
    docker buildx build \
        --file docker/factory.Dockerfile \
        --build-arg "ACF_VERSION=${version}" \
        --build-arg "ACF_COMMIT=${commit}" \
        --tag "${image}" \
        "$@" .
}

build_native_and_check() {
    local start end size
    start="$(date +%s)"
    build --platform "${native}" --load
    end="$(date +%s)"
    size="$(docker image inspect --format '{{.Size}}' "${image}")"
    printf '%s\t%s\t%s\t%ss\t%sB\n' "$(date -u +%FT%TZ)" "${tag}" "${native}" \
        "$((end - start))" "${size}" | tee -a build/image-metrics.tsv
    scripts/check-image-env.sh "${image}"
    echo "${image}" > build/last-image
}

case "${mode}" in
    --load)
        build_native_and_check
        ;;
    --all)
        build --platform "${PLATFORMS}"
        ;;
    --push)
        build_native_and_check
        build --platform "${PLATFORMS}" --push
        ;;
esac
echo "${image}"
