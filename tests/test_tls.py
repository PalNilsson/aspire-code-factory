import logging
import os
from pathlib import Path

import pytest

from aspire_cf import tls


def cert(name: str) -> str:
    return f"-----BEGIN CERTIFICATE-----\n{name}\n-----END CERTIFICATE-----\n"


@pytest.fixture
def system(tmp_path: Path) -> Path:
    path = tmp_path / "system.pem"
    path.write_text(cert("SYSTEM"), encoding="ascii")
    return path


@pytest.fixture
def extra(tmp_path: Path) -> Path:
    d = tmp_path / "extra"
    d.mkdir()
    (d / "b.pem").write_text(cert("B"), encoding="ascii")
    (d / "a.crt").write_text(cert("A"), encoding="ascii")
    (d / "dup.pem").write_text(cert("B"), encoding="ascii")  # same as b.pem
    (d / "a.signing_policy").write_text("not a cert", encoding="ascii")
    (d / "notes.pem").write_text("no certificate here", encoding="ascii")
    return d


def test_bundle_combines_system_and_extra(system: Path, extra: Path, tmp_path: Path) -> None:
    bundle = tls.build_ca_bundle(system, [extra], tmp_path / "out")
    text = bundle.read_text(encoding="ascii")
    assert text == cert("SYSTEM") + cert("A") + cert("B")
    assert oct(bundle.stat().st_mode & 0o777) == "0o644"


def test_missing_extra_directory_is_skipped(
    system: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        bundle = tls.build_ca_bundle(system, [tmp_path / "absent"], tmp_path / "out")
    assert bundle.read_text(encoding="ascii") == cert("SYSTEM")
    assert "not found" in caplog.text


def test_empty_bundle_is_refused(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="no CA certificates"):
        tls.build_ca_bundle(None, [], tmp_path / "out")


def test_install_sets_environment(
    system: Path, extra: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tls, "system_cafile", lambda: system)
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
    bundle = tls.install_ca_bundle([extra], tmp_path / "out")
    assert os.environ["SSL_CERT_FILE"] == str(bundle)
    assert os.environ["REQUESTS_CA_BUNDLE"] == str(bundle)


def test_system_cafile_found_on_this_machine() -> None:
    found = tls.system_cafile()
    assert found is None or found.is_file()
