import hashlib
import stat
from pathlib import Path

import pytest

from aspire_cf.store import ArtifactError, ArtifactStore


@pytest.fixture
def artifacts(tmp_path: Path) -> ArtifactStore:
    return ArtifactStore(tmp_path / "artifacts")


def test_put_and_read_by_digest(artifacts: ArtifactStore) -> None:
    digest = artifacts.put(b"hello")
    assert digest == hashlib.sha256(b"hello").hexdigest()
    assert artifacts.read(digest) == b"hello"
    assert artifacts.exists(digest)
    assert artifacts.path(digest).parent.name == digest[:2]


def test_identical_content_is_stored_once(artifacts: ArtifactStore) -> None:
    assert artifacts.put(b"same") == artifacts.put(b"same")
    assert len([p for p in (artifacts.root / "sha256").rglob("*") if p.is_file()]) == 1


def test_put_file_streams_large_content(artifacts: ArtifactStore, tmp_path: Path) -> None:
    source = tmp_path / "big.log"
    data = b"0123456789abcdef" * 200_000  # several chunks
    source.write_bytes(data)
    assert artifacts.read(artifacts.put_file(source)) == data


def test_stored_files_are_read_only_and_tmp_is_clean(artifacts: ArtifactStore) -> None:
    mode = stat.S_IMODE(artifacts.path(artifacts.put(b"x")).stat().st_mode)
    assert mode == 0o440
    assert list((artifacts.root / "tmp").iterdir()) == []


def test_failed_put_leaves_no_temporary_file(artifacts: ArtifactStore, tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        artifacts.put_file(tmp_path / "missing")
    assert list((artifacts.root / "tmp").iterdir()) == []


def test_corrupt_artifact_is_detected(artifacts: ArtifactStore) -> None:
    digest = artifacts.put(b"original")
    path = artifacts.path(digest)
    path.chmod(0o640)
    path.write_bytes(b"tampered")
    with pytest.raises(ArtifactError, match="corrupt"):
        artifacts.read(digest)


def test_missing_artifact(artifacts: ArtifactStore) -> None:
    with pytest.raises(ArtifactError, match="missing"):
        artifacts.read("0" * 64)


@pytest.mark.parametrize("bad", ["", "../../etc/passwd", "A" * 64, "0" * 63])
def test_malformed_digests_are_refused(artifacts: ArtifactStore, bad: str) -> None:
    with pytest.raises(ArtifactError, match="not a SHA-256 digest"):
        artifacts.path(bad)
