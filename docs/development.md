# Development

[← README](../README.md)

## Prerequisites

| Tool | Why |
|---|---|
| uv (version pinned in `pyproject.toml`) | Provides Python (`.python-version`), dependencies and tools from `uv.lock` |
| Colima, Docker CLI, Compose, Buildx | Images and Compose on the Mac (D27) |
| git, openssl, curl | Build and smoke-test scripts |

Install exactly the pinned uv (`required-version` in `pyproject.toml`); uv
refuses to run otherwise. With the standalone installer, later changes are
one `uv self update <version>`:

```
curl -LsSf https://astral.sh/uv/0.13.17/install.sh | sh
```

`pip install uv==<version>` in any virtual environment also works. uv
manages the project's own `.venv`; no other virtual environment is needed.

## Check

```
scripts/check.sh            # format, lint, mypy and pyright (strict), shellcheck, pytest
scripts/check.sh -k api     # extra arguments go to pytest
```

CI and the release workflow run exactly this script. Tests also enforce
repository rules: exact pins, actions pinned by SHA, container rules, doc
links, and that core imports only the standard library and its declared
dependencies (D17). The redaction corpus (`tests/redaction_corpus/`) fails
the check if a planted secret or identifier gets through.

## Run without containers

```
scripts/dev-secrets.sh      # creates .secrets/api_token (git-ignored)
ACF_API_TOKEN_FILE=.secrets/api_token uv run acf serve
curl localhost:8080/readyz
curl -H "Authorization: Bearer $(cat .secrets/api_token)" localhost:8080/api/v1/version
```

## Containers on the Mac

```
brew install colima docker docker-compose docker-buildx
colima start --vm-type vz --vz-rosetta --cpu 4 --memory 8 --disk 60
```

Keep the repository under `$HOME`, which Colima mounts by default. Homebrew's
Compose and Buildx plugins need
`"cliPluginsExtraDirs": ["/opt/homebrew/lib/docker/cli-plugins"]` in
`~/.docker/config.json`.

## Build, test and run images

```
scripts/build-images.sh                            # prints the image name
scripts/smoke-image.sh "$(cat build/last-image)"   # hardened start-up test
ACF_IMAGE_TAG=<tag> docker compose up -d
```

| Mode | Platforms | Result |
|---|---|---|
| `--load` (default) | Native | Loaded locally; image env check run |
| `--all` | amd64 + arm64 | Build cache only |
| `--push` | amd64 + arm64 | Native build and env check first, then pushed to `ghcr.io` |

`--all` and `--push` need a multi-platform builder:
`docker buildx create --name acf --driver docker-container --use`.
Size and build time are appended to `build/image-metrics.tsv`.

Releases: push a tag `v<version>` matching `pyproject.toml`; the release
workflow pushes `ghcr.io/palnilsson/aspire-factory:<version>-<commit>`. Make
the package public once, so the cluster pulls it without credentials.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `ACF_API_TOKEN_FILE` | required | File holding the API token (at least 32 characters) |
| `ACF_HOST` | `127.0.0.1` (`0.0.0.0` in the image) | Listen address |
| `ACF_PORT` | `8080` | Listen port |
| `ACF_LOG_LEVEL` | `info` | `debug`, `info`, `warning`, `error` |
| `ACF_RUNTIME_DIR` | `<tmp>/aspire-cf` | Writable scratch, e.g. the CA bundle |
| `ACF_DATA_DIR` | `./data` (`/data` in the image) | Task store: database and artifacts |
| `ACF_EXTRA_CA_DIRS` | empty | `:`-separated CA directories added to the bundle |

Secrets are read only from `<NAME>_FILE`; if `<NAME>` itself is set, the
service refuses to start. `/healthz` and `/readyz` are the only routes without
authentication. The service also refuses to start if the store cannot be
opened; `/readyz` includes a database check.

## Task store

```
uv run acf store events [--task <id>] [--after <seq>]   # the log as JSON lines
uv run acf store rebuild                                 # projections from the log
```

Both use `ACF_DATA_DIR` and need no API token. See
[data model](data-model.md).

## Tasks

Tasks run in the CLI process; no model is called yet. `--backend fake` runs
the fake agent in-process; `--backend sandbox-fake` runs it in a sandbox per
stage run (`--runner docker --image <image>`, or `--runner process` without
isolation). Sandbox backends pin repository commits at intake, so they need
the repositories to be reachable. See [stages](stages.md) for what the
orchestrator does and [interfaces](interfaces.md) for the sandbox layout.

```
uv run acf task submit examples/hello --text "Fix the typo" --label trivial --backend fake
uv run acf task submit examples/hello --file request.md --backend fake \
    --fake implement=FAIL,ready --fake-cost 0.25      # script outcomes per attempt
uv run acf task list [--state needs_human]
uv run acf task show <task>                           # timeline with times and run ids
uv run acf task replay <task> examples/hello --backend fake   # exit 1 if the path differs
uv run acf task run <task> examples/hello --backend fake [--recover]
uv run acf task cancel <task>
```

Sandboxes in Docker, with the factory image as sandbox image:

```
scripts/build-images.sh
uv run acf task submit examples/hello --text "Fix the typo" --label trivial \
    --backend sandbox-fake --image "$(cat build/last-image)"
scripts/smoke-sandbox.sh "$(cat build/last-image)"        # task, retry, replay, cleanup
ACF_TEST_SANDBOX_IMAGE="$(cat build/last-image)" uv run pytest tests/test_docker_runner.py
```

`ACF_DATA_DIR` must be under a directory the engine can mount (under
`$HOME` with Colima, which does not mount `/tmp` or `/var/folders`);
`ACF_DATA_DIR/runs` holds run directories while they run,
`ACF_DATA_DIR/repos` the repository mirrors. The smoke script and the
Docker tests therefore work under `build/` (tests: `ACF_TEST_SANDBOX_DIR`
to change it).

`--fake STAGE=STEP[,STEP...]` gives the outcome of each attempt of a stage;
a step is a declared outcome, `FAIL`, `TIMEOUT` or `INVALID` (an undeclared
outcome). Later attempts use the stage's first declared outcome.

## Dependencies

```
uv add --bounds exact <package>==<version>               # runtime
uv add --group dev --bounds exact <package>==<version>   # development
```

Commit `uv.lock` with the change.
