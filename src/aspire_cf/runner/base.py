"""The runner interface: one isolated sandbox per stage run (docs/interfaces.md)."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol


class RunnerError(RuntimeError):
    """A runner is not usable, or a sandbox could not be started."""


@dataclass(frozen=True)
class Limits:
    cpus: float = 2.0
    memory: str = "4g"
    pids: int = 512
    tmp_size: str = "512m"


@dataclass(frozen=True)
class SandboxSpec:
    """Everything a runner needs to start one sandbox.

    ``inputs``, ``outputs`` and ``workspace`` are host directories that
    appear as ``/inputs`` (read-only), ``/outputs`` and ``/workspace``;
    ``home`` is host scratch space for runners without their own.
    ``command`` follows the image's entry point (``acf`` in our images).
    """

    run: str
    task: str
    image: str
    command: tuple[str, ...]
    inputs: Path
    outputs: Path
    workspace: Path
    home: Path
    workdir: str = "/workspace"
    env: Mapping[str, str] = field(default_factory=dict[str, str])
    limits: Limits = Limits()


@dataclass(frozen=True)
class SandboxStatus:
    running: bool
    exit_code: int | None = None


class Runner(Protocol):
    name: str

    def check(self, image: str | None) -> None:
        """Raise :class:`RunnerError` if sandboxes (of ``image``) cannot be started."""
        ...

    def start(self, spec: SandboxSpec) -> None: ...

    def status(self, run: str) -> SandboxStatus: ...

    def logs(self, run: str) -> bytes:
        """The sandbox's output so far (its tail, size-capped)."""
        ...

    def cancel(self, run: str) -> None:
        """Stop the sandbox; it stays until :meth:`cleanup`."""
        ...

    def cleanup(self, run: str) -> None:
        """Remove the sandbox; safe to call more than once."""
        ...
