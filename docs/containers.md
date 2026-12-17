# Containers

[← README](../README.md)

Everything runs in containers from Phase 1: on a Mac, on aipanda033, and on
the PanDA Kubernetes resource at CERN. The rules below include lessons from
containerizing Bamboo MCP, which runs on aipanda033 but has not yet reached
Kubernetes.

## Images

| Image | Runs | aipanda033 / Mac | Kubernetes |
|---|---|---|---|
| Factory service | API, orchestrator, dashboard and chat UI files | Compose service | Deployment |
| Worker sandbox | One stage run (per factory, e.g. pilot) | Container per run | Job per run |
| Executor service | Pack executors, e.g. PanDA test jobs | Compose service | Deployment |

## Build

- Base `python:3.12-slim-bookworm`, virtual environment in `/opt/venv`,
  `tini` as PID 1 (agents start many subprocesses): the static release
  binary, pinned by SHA-256, as Debian bookworm has no tini package.
- amd64 is required (the cluster); arm64 too, so sandboxes run natively on
  the Mac.
- One build script: fixed platforms, tag `<version>-<commit>`, refuses a
  dirty tree, records the commit in the image. Never `latest`.
- Lock file installed with `--no-deps`, then `pip check`.
- Allow-list `.dockerignore` (`**`, then `!` entries).
- Write a default account into the image (`aspire`, UID 10001, GID 0): git,
  ssh and Apptainer fail on an unknown UID. Any other UID also works because
  every writable path belongs to group 0; sandboxes that run as another UID
  and need an account use nss_wrapper.
- Record image size and build time from the first build.
- Every image passes a smoke test before release: arbitrary UID, read-only
  root, no capabilities, refuses to start without credentials.
  Commands: [development](development.md).
- **Registry: GitHub Container Registry** (`ghcr.io/<owner>/aspire-…`, lower
  case), not the CERN registries. Release images are built by GitHub Actions
  from tags; public packages need no pull credentials on the cluster.

## Run

- **Arbitrary UID, read-only root filesystem.** Every write location is a
  declared volume; sandboxes need `/workspace`, `/outputs`, `$HOME` and
  caches.
- **Configuration from environment variables; secrets as files** under
  `/run/secrets/aspire`, read by one loader (`<NAME>_FILE`, no fallback).
  Never `-e` for secrets. Check every image with `docker run --rm <image> env`
  before pushing.
- **One CA bundle** built at start-up from the system CAs plus the CERN CAs
  (from `/cvmfs` where present, a mounted copy on the Mac), set in
  `SSL_CERT_FILE` and `REQUESTS_CA_BUNDLE`.
- **Authentication on by default.** The API refuses to start without
  credentials.
- **`/healthz` and `/readyz` in the first commit.** Quiet stdout (warnings,
  errors, a short timeline); details go to the event log.
- **Cleanup from the start.** Sandboxes, workspaces and images fill disks
  fast (aipanda033 shares 80 GB between `/` and `/data`); the runner removes
  them and the factory prunes old artifacts.
- **No host-specific paths in code.**

## Sandboxes

The docker runner starts each stage run as `acf-<run>`, labelled with run
and task, with `--read-only`, `--cap-drop ALL`, `no-new-privileges`,
`--network none`, `--pull never`, CPU, memory and process limits, a tmpfs
`/tmp` (also `$HOME`), and the caller's UID with group 0 (10001 when the
caller is root; never root). Run directories are group-writable for group 0.
`/inputs` holds redacted copies (D28). No network is stricter than D28
allows; it stays until the model gateway, which sandboxes will reach
through a dedicated network (Phase 1 step 8). Workers that declare
`secrets` or `egress` are refused for now.
`scripts/smoke-sandbox.sh <image>` runs `examples/hello` this way. Until a
harness image exists (Phase 1 step 8), the factory image is the sandbox
image: its `acf sandbox fake` is the fake agent.

## Known risks for ASPIRE

| Risk | Why | Mitigation to test |
|---|---|---|
| Sandbox network isolation on aipanda033 | The host firewall blocks Docker's bridge network, so Bamboo uses `--network host`, which allows any egress | Firewall rule for a dedicated network, or an egress proxy on the host |
| Starting sandboxes on aipanda033 | Docker there runs as root; access to it is root-equivalent | A rootless runtime, or a small root helper with a fixed command set |
| Creating Jobs on Kubernetes | Needs an RBAC role in our namespace | Ask the cluster admins early |
| Apptainer in sandboxes | Needs user namespaces; a restricted Pod Security level will likely refuse it | Keep it out of the default sandbox |
| Long requests | Streams and long agent steps cross ingress timeouts | Set ingress timeouts above the longest step |
| Sandbox disk use | Bind-mounted `/outputs` and `/workspace` have no size limit; only reading the outputs is capped | A volume or filesystem quota per run |
| Orphaned sandboxes | If the orchestrator dies, its container (labelled `acf.run`) keeps running | `acf task run --recover` with the same runner removes it; a periodic sweep once a service drives tasks |

## Ask the cluster admins before writing manifests

Namespace and quotas; RBAC to create Jobs; Pod Security level; NetworkPolicy
for egress allowlists; ReadWriteMany storage; ingress, TLS, DNS alias and
timeouts; `/cvmfs` in pods; pulling from `ghcr.io`.
These have lead time.

## Operations

A runbook is written during the first deployment. Every command is complete
as written, with its checks on the same line.
