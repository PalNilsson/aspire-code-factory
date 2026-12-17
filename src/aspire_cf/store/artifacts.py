"""Content-addressed artifact files.

An artifact is stored once under its SHA-256 digest::

    <root>/sha256/<first two hex digits>/<digest>

Files are written to ``<root>/tmp`` first and renamed into place, so a
reader never sees a partial file. Stored files are read-only, and every read
checks the digest. Which task or run an artifact belongs to is recorded by
``artifact.created`` events, not here; one file may serve several tasks.
"""

import hashlib
import os
import re
import tempfile
from collections.abc import Iterable
from pathlib import Path

_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_CHUNK = 1 << 20


class ArtifactError(RuntimeError):
    """An artifact is missing, corrupt or the digest is malformed."""


class ArtifactStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._objects = root / "sha256"
        self._tmp = root / "tmp"
        self._objects.mkdir(parents=True, exist_ok=True)
        self._tmp.mkdir(parents=True, exist_ok=True)

    def path(self, digest: str) -> Path:
        if not _DIGEST.match(digest):
            raise ArtifactError(f"not a SHA-256 digest: {digest[:80]!r}")
        return self._objects / digest[:2] / digest

    def exists(self, digest: str) -> bool:
        return self.path(digest).is_file()

    def put(self, data: bytes) -> str:
        """Store ``data`` and return its digest."""
        return self._store([data])

    def put_file(self, source: Path) -> str:
        """Store a file's content without reading it into memory at once."""

        def chunks() -> Iterable[bytes]:
            with source.open("rb") as handle:
                while chunk := handle.read(_CHUNK):
                    yield chunk

        return self._store(chunks())

    def read(self, digest: str) -> bytes:
        """Return the content, or raise :class:`ArtifactError` if it is missing or corrupt."""
        path = self.path(digest)
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            raise ArtifactError(f"artifact {digest} is missing") from None
        if hashlib.sha256(data).hexdigest() != digest:
            raise ArtifactError(f"artifact {digest} is corrupt")
        return data

    def _store(self, chunks: Iterable[bytes]) -> str:
        sha = hashlib.sha256()
        fd, name = tempfile.mkstemp(dir=self._tmp, prefix="put-")
        tmp = Path(name)
        try:
            with os.fdopen(fd, "wb") as handle:
                for chunk in chunks:
                    sha.update(chunk)
                    handle.write(chunk)
                handle.flush()
                os.fsync(handle.fileno())
            digest = sha.hexdigest()
            target = self.path(digest)
            if target.is_file():
                return digest  # already stored; content is identical by construction
            target.parent.mkdir(exist_ok=True)
            tmp.chmod(0o440)  # group 0 can read under an arbitrary UID (docs/containers.md)
            tmp.replace(target)
            return digest
        finally:
            tmp.unlink(missing_ok=True)
