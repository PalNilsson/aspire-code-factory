# Factory service image: API and orchestrator. Rules: docs/containers.md.
# Build with scripts/build-images.sh, never by hand: it fixes the platforms,
# the <version>-<commit> tag and refuses a dirty tree.

ARG PYTHON_IMAGE=python:3.12.13-slim-bookworm

# ---------------------------------------------------------------- build stage
FROM ${PYTHON_IMAGE} AS build

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN pip install uv==0.13.17

WORKDIR /src
COPY pyproject.toml uv.lock README.md LICENSE ./
# Locked runtime dependencies only, with hashes; installed without resolution.
RUN uv export --frozen --no-dev --no-emit-project --format requirements-txt \
        --output-file /tmp/requirements.lock \
 && python -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-deps --require-hashes -r /tmp/requirements.lock

COPY src ./src
RUN uv build --wheel --out-dir /tmp/dist \
 && /opt/venv/bin/pip install --no-deps /tmp/dist/*.whl \
 && /opt/venv/bin/pip check

# -------------------------------------------------------------- runtime stage
FROM ${PYTHON_IMAGE} AS runtime

ARG ACF_VERSION
ARG ACF_COMMIT
RUN test -n "${ACF_VERSION}" && test -n "${ACF_COMMIT}" \
    || { echo "ACF_VERSION and ACF_COMMIT are required; use scripts/build-images.sh" >&2; exit 1; }

# tini as PID 1: agents start many subprocesses.
RUN apt-get update \
 && apt-get install -y --no-install-recommends tini=0.19.0-1 \
 && rm -rf /var/lib/apt/lists/*

# A known account for the default UID (git, ssh and Apptainer fail on unknown
# UIDs). Any other UID also works: every writable path belongs to group 0,
# which Docker and Kubernetes give an arbitrary UID.
RUN useradd --uid 10001 --gid 0 --home-dir /home/aspire --no-create-home \
        --shell /usr/sbin/nologin aspire \
 && mkdir -p /home/aspire /data \
 && chown 10001:0 /home/aspire /data \
 && chmod 2775 /home/aspire /data

COPY --from=build /opt/venv /opt/venv

ENV PATH=/opt/venv/bin:${PATH} \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/home/aspire \
    ACF_HOST=0.0.0.0 \
    ACF_PORT=8080 \
    ACF_RUNTIME_DIR=/tmp/aspire-cf \
    ACF_DATA_DIR=/data \
    ACF_BUILD_COMMIT=${ACF_COMMIT}

LABEL org.opencontainers.image.title="aspire-factory" \
      org.opencontainers.image.source="https://github.com/PalNilsson/aspire-code-factory" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.version="${ACF_VERSION}" \
      org.opencontainers.image.revision="${ACF_COMMIT}"

# Writable locations are declared by the runtime (Compose, Kubernetes), not
# here: /tmp (tmpfs) and /data (volume). The root filesystem stays read-only.
USER 10001:0
EXPOSE 8080
ENTRYPOINT ["/usr/bin/tini", "--", "acf"]
CMD ["serve"]
