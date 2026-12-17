from pathlib import Path

import pytest

from aspire_cf.secrets import SecretError, read_secret


def write(tmp_path: Path, content: str) -> Path:
    path = tmp_path / "secret"
    path.write_text(content, encoding="utf-8")
    return path


def test_reads_file_named_by_file_variable(tmp_path: Path) -> None:
    path = write(tmp_path, "s3cr3t\n")
    assert read_secret("MY_TOKEN", {"MY_TOKEN_FILE": str(path)}).get_secret_value() == "s3cr3t"


def test_keeps_multiline_content_but_drops_trailing_newlines(tmp_path: Path) -> None:
    pem = "-----BEGIN KEY-----\nabc\n-----END KEY-----"
    path = write(tmp_path, pem + "\r\n\n")
    assert read_secret("KEY", {"KEY_FILE": str(path)}).get_secret_value() == pem


def test_refuses_secret_in_environment_variable(tmp_path: Path) -> None:
    path = write(tmp_path, "from-file")
    with pytest.raises(SecretError, match="must be files") as excinfo:
        read_secret("MY_TOKEN", {"MY_TOKEN": "from-env", "MY_TOKEN_FILE": str(path)})
    assert "from-env" not in str(excinfo.value)


def test_missing_file_variable() -> None:
    with pytest.raises(SecretError, match="MY_TOKEN_FILE is not set"):
        read_secret("MY_TOKEN", {})


@pytest.mark.parametrize("kind", ["missing", "directory"])
def test_unreadable_path(tmp_path: Path, kind: str) -> None:
    path = tmp_path / "nope"
    if kind == "directory":
        path.mkdir()
    with pytest.raises(SecretError, match="cannot read MY_TOKEN_FILE"):
        read_secret("MY_TOKEN", {"MY_TOKEN_FILE": str(path)})


@pytest.mark.parametrize("content", ["", "\n", "   \n"])
def test_empty_secret(tmp_path: Path, content: str) -> None:
    path = write(tmp_path, content)
    with pytest.raises(SecretError, match="is empty"):
        read_secret("MY_TOKEN", {"MY_TOKEN_FILE": str(path)})


@pytest.mark.parametrize("name", ["lower", "MY_TOKEN_FILE", "1ABC", "A-B", ""])
def test_invalid_names(name: str) -> None:
    with pytest.raises(ValueError, match="invalid secret name"):
        read_secret(name, {})


def test_value_hidden_in_repr(tmp_path: Path) -> None:
    path = write(tmp_path, "s3cr3t")
    secret = read_secret("MY_TOKEN", {"MY_TOKEN_FILE": str(path)})
    assert "s3cr3t" not in repr(secret)
    assert "s3cr3t" not in str(secret)
