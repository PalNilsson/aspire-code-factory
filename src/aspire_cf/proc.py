"""Running external programs (git, docker): argument lists only, never a shell."""

import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path


class CommandError(RuntimeError):
    """A program could not be started, timed out or exited with an error."""


def run(
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    timeout: float = 600,
    merge_stderr: bool = False,
) -> str:
    """Run ``argv`` and return its standard output, or raise :class:`CommandError`.

    With ``merge_stderr``, standard error is interleaved into the returned output.
    """
    try:
        done = subprocess.run(  # noqa: S603 - an argument list from our own code, no shell
            list(argv),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE,
            text=True,
            errors="replace",
            env=None if env is None else dict(env),
            cwd=cwd,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CommandError(f"{argv[0]}: {exc}") from None
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip()[-800:]
        raise CommandError(f"{' '.join(argv[:3])} … exited with {done.returncode}: {detail}")
    return done.stdout
