"""Sandboxes as plain local processes: the same layout, no isolation.

For tests and for trying a factory without a container engine. The command
runs as ``python -m aspire_cf.cli <command>`` from this installation, with a
minimal environment and the sandbox paths moved by environment variables.
Never use it for untrusted agents.
"""

import os
import signal
import subprocess
import sys
from pathlib import PurePosixPath
from typing import IO

from aspire_cf.runner.base import RunnerError, SandboxSpec, SandboxStatus
from aspire_cf.sandbox import ENV_INPUTS, ENV_OUTPUTS, ENV_WORKSPACE, WORKSPACE

MAX_LOG_BYTES = 1 << 20


class ProcessRunner:
    name = "process"

    def __init__(self) -> None:
        self._procs: dict[str, subprocess.Popen[bytes]] = {}
        self._logs: dict[str, IO[bytes]] = {}

    def check(self, image: str | None) -> None:
        """Always usable; the image is ignored."""

    def start(self, spec: SandboxSpec) -> None:
        if spec.run in self._procs:
            raise RunnerError(f"sandbox for {spec.run} already exists")
        workdir = PurePosixPath(spec.workdir).relative_to(WORKSPACE)
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(spec.home),
            "LANG": "C.UTF-8",
            ENV_INPUTS: str(spec.inputs),
            ENV_OUTPUTS: str(spec.outputs),
            ENV_WORKSPACE: str(spec.workspace),
            **spec.env,
        }
        log = (spec.home / "sandbox.log").open("w+b")
        try:
            self._procs[spec.run] = subprocess.Popen(  # noqa: S603 - our own interpreter
                [sys.executable, "-I", "-m", "aspire_cf.cli", *spec.command],
                cwd=spec.workspace / workdir,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as exc:
            log.close()
            raise RunnerError(f"cannot start {spec.run}: {exc}") from None
        self._logs[spec.run] = log

    def _proc(self, run: str) -> subprocess.Popen[bytes]:
        try:
            return self._procs[run]
        except KeyError:
            raise RunnerError(f"no sandbox for {run}") from None

    def status(self, run: str) -> SandboxStatus:
        code = self._proc(run).poll()
        return SandboxStatus(running=code is None, exit_code=code)

    def logs(self, run: str) -> bytes:
        log = self._logs.get(run)
        if log is None:
            return b""
        log.flush()
        log.seek(0)
        return log.read()[-MAX_LOG_BYTES:]

    def cancel(self, run: str) -> None:
        process = self._proc(run)
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()

    def cleanup(self, run: str) -> None:
        if run in self._procs:
            self.cancel(run)
            del self._procs[run]
        log = self._logs.pop(run, None)
        if log is not None:
            log.close()
