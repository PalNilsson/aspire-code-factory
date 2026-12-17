import pytest

from aspire_cf import __version__, cli


def test_version(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ACF_BUILD_COMMIT", raising=False)
    assert cli.main(["version"]) == 0
    assert capsys.readouterr().out == f"aspire-cf {__version__} (commit unknown)\n"


def test_serve_refuses_to_start_without_token(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ACF_API_TOKEN_FILE", raising=False)
    monkeypatch.delenv("ACF_API_TOKEN", raising=False)
    assert cli.main(["serve"]) == 2
    assert "ACF_API_TOKEN_FILE is not set" in capsys.readouterr().err


def test_command_required() -> None:
    with pytest.raises(SystemExit):
        cli.main([])
