"""Sandboxes as local Docker containers (also Colima and Podman's docker CLI).

Each sandbox runs hardened: arbitrary UID (the caller's, or 10001 if the
caller is root; always group 0, which owns the run directories), read-only
root filesystem, no capabilities, no new privileges, CPU, memory and process
limits, and no network. ``/inputs`` is mounted read-only. The runner never
pulls images; build or pull them first. Containers are named
``acf-<run>`` and labelled with run and task.

No network is stricter than D28 allows: inputs are not redacted until the
redaction filter exists, and models are not reachable before the gateway.
"""

import contextlib
import os
from collections.abc import Sequence

from aspire_cf import proc
from aspire_cf.runner.base import RunnerError, SandboxSpec, SandboxStatus

MAX_LOG_BYTES = 1 << 20
#: The account our images define; used when the caller is root.
DEFAULT_UID = 10001
_RUNNING = {"created", "running", "restarting", "paused"}


def container_name(run: str) -> str:
    return f"acf-{run}"


def _mount(source: str, target: str, *, readonly: bool = False) -> str:
    if "," in source or "=" in source:
        raise RunnerError(f"cannot mount {source!r}: ',' and '=' are not allowed in paths")
    return f"type=bind,source={source},target={target}" + (",readonly" if readonly else "")


def run_arguments(spec: SandboxSpec, uid: int) -> list[str]:
    """The ``docker run`` arguments for ``spec`` (after the ``docker`` executable)."""
    limits = spec.limits
    env = {
        "HOME": "/tmp",  # noqa: S108 - a private tmpfs in the container
        # Workspaces belong to the caller's UID, which git may not recognise.
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "safe.directory",
        "GIT_CONFIG_VALUE_0": "*",
        **spec.env,
    }
    args = [
        "run",
        "--detach",
        "--name",
        container_name(spec.run),
        "--label",
        f"acf.run={spec.run}",
        "--label",
        f"acf.task={spec.task}",
        "--pull",
        "never",
        "--user",
        f"{uid}:0",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--network",
        "none",
        "--cpus",
        f"{limits.cpus:g}",
        "--memory",
        limits.memory,
        "--pids-limit",
        str(limits.pids),
        "--tmpfs",
        f"/tmp:size={limits.tmp_size},mode=1777",  # noqa: S108 - inside the container
        "--mount",
        _mount(str(spec.inputs), "/inputs", readonly=True),
        "--mount",
        _mount(str(spec.outputs), "/outputs"),
        "--mount",
        _mount(str(spec.workspace), "/workspace"),
        "--workdir",
        spec.workdir,
    ]
    for key, value in env.items():
        args += ["--env", f"{key}={value}"]
    return [*args, spec.image, *spec.command]


class DockerRunner:
    name = "docker"

    def __init__(self, docker: str = "docker", *, uid: int | None = None) -> None:
        self._docker = docker
        # Never root in a sandbox; group 0 still gives access to the run directories.
        self._uid = (os.getuid() or DEFAULT_UID) if uid is None else uid
        if self._uid == 0:
            raise RunnerError("sandboxes must not run as root")

    def _run(self, args: Sequence[str], timeout: float = 120, *, merge: bool = False) -> str:
        try:
            return proc.run([self._docker, *args], timeout=timeout, merge_stderr=merge)
        except proc.CommandError as exc:
            raise RunnerError(str(exc)) from None

    def check(self, image: str | None) -> None:
        self._run(["version", "--format", "{{.Server.Version}}"])
        if image is not None:
            try:
                self._run(["image", "inspect", "--format", "{{.Id}}", image])
            except RunnerError:
                raise RunnerError(
                    f"image {image} is not available locally; build or pull it first "
                    "(the runner never pulls)"
                ) from None

    def start(self, spec: SandboxSpec) -> None:
        try:
            self._run(run_arguments(spec, self._uid))
        except RunnerError as exc:
            if "bind source path does not exist" in str(exc):
                raise RunnerError(
                    f"{exc}\nThe container engine cannot see {spec.inputs.parent}: put "
                    "ACF_DATA_DIR under a directory it mounts (with Colima: under $HOME)"
                ) from None
            raise

    def status(self, run: str) -> SandboxStatus:
        out = self._run(
            ["inspect", "--format", "{{.State.Status}} {{.State.ExitCode}}", container_name(run)]
        )
        state, _, code = out.strip().partition(" ")
        if state in _RUNNING:
            return SandboxStatus(running=True)
        return SandboxStatus(
            running=False, exit_code=int(code) if code.lstrip("-").isdigit() else None
        )

    def logs(self, run: str) -> bytes:
        try:
            out = self._run(["logs", "--tail", "2000", container_name(run)], merge=True)
        except RunnerError as exc:
            return f"(logs unavailable: {exc})\n".encode()
        return out.encode()[-MAX_LOG_BYTES:]

    def cancel(self, run: str) -> None:
        with contextlib.suppress(RunnerError):  # already stopped
            self._run(["kill", container_name(run)])

    def cleanup(self, run: str) -> None:
        with contextlib.suppress(RunnerError):
            self._run(["rm", "--force", container_name(run)])
