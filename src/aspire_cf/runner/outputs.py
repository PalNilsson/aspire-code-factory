"""Read a sandbox's ``/outputs`` safely on the host.

The sandbox wrote these files, so they are hostile until checked: nothing
is followed through a symbolic link (a link to ``/etc/passwd`` would
resolve on the host), only regular files are read, and count and sizes are
capped. A violation fails the run.
"""

import errno
import os
import stat
from pathlib import Path

from aspire_cf.orchestrator.result import MAX_ARTIFACTS
from aspire_cf.sandbox import ARTIFACTS_DIR, RESULT_FILE

MAX_RESULT_BYTES = 1 << 20
MAX_FILE_BYTES = 64 << 20
MAX_TOTAL_BYTES = 256 << 20

_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_DIR_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY


class OutputError(ValueError):
    """The sandbox's outputs break the rules."""


def _read(dir_fd: int, name: str, limit: int) -> bytes | None:
    """A regular file's content, or None if it does not exist."""
    try:
        fd = os.open(name, _FLAGS, dir_fd=dir_fd)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise OutputError(f"{name} is a symbolic link") from None
        raise OutputError(f"{name} cannot be read: {exc.strerror}") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OutputError(f"{name} is not a regular file")
        if info.st_size > limit:
            raise OutputError(f"{name} is larger than {limit} bytes")
        with os.fdopen(os.dup(fd), "rb") as handle:
            data = handle.read(limit + 1)
        if len(data) > limit:
            raise OutputError(f"{name} is larger than {limit} bytes")
        return data
    finally:
        os.close(fd)


def collect_outputs(outputs: Path) -> tuple[bytes | None, dict[str, bytes]]:
    """``result.json`` (None if missing) and the files in ``artifacts/``."""
    root = os.open(outputs, _DIR_FLAGS)
    try:
        result = _read(root, RESULT_FILE, MAX_RESULT_BYTES)
        try:
            folder = os.open(ARTIFACTS_DIR, _DIR_FLAGS, dir_fd=root)
        except FileNotFoundError:
            return result, {}
        except OSError:
            raise OutputError(f"{ARTIFACTS_DIR} is not a directory") from None
        try:
            with os.scandir(folder) as entries:
                names = sorted(entry.name for entry in entries)
            if len(names) > MAX_ARTIFACTS:
                raise OutputError(f"{len(names)} files in {ARTIFACTS_DIR}; at most {MAX_ARTIFACTS}")
            files: dict[str, bytes] = {}
            total = 0
            for name in names:
                data = _read(folder, name, MAX_FILE_BYTES)
                if data is None:
                    continue  # removed while we read
                total += len(data)
                if total > MAX_TOTAL_BYTES:
                    raise OutputError(f"artifacts are larger than {MAX_TOTAL_BYTES} bytes")
                files[name] = data
            return result, files
        finally:
            os.close(folder)
    finally:
        os.close(root)
