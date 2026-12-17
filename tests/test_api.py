import pytest
from fastapi.testclient import TestClient

from aspire_cf import __version__
from aspire_cf.api import create_app
from aspire_cf.settings import Settings
from aspire_cf.store import Store, StoreError


def test_healthz_needs_no_auth(client: TestClient) -> None:
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_readyz_ready_after_startup(client: TestClient) -> None:
    r = client.get("/readyz")
    assert r.status_code == 200
    assert r.json() == {"status": "ready", "checks": {"startup": "ok", "database": "ok"}}


def test_readyz_not_ready_before_startup(settings: Settings) -> None:
    c = TestClient(create_app(settings))  # no context manager: lifespan has not run
    r = c.get("/readyz")
    assert r.status_code == 503
    assert r.json()["checks"] == {"startup": "failed", "database": "failed"}


def test_readyz_reports_failing_and_raising_checks(settings: Settings) -> None:
    app = create_app(settings)

    def boom() -> bool:
        raise RuntimeError("db down")

    app.state.readiness.register("db", lambda: False)
    app.state.readiness.register("cache", boom)
    with TestClient(app) as c:
        r = c.get("/readyz")
    assert r.status_code == 503
    assert r.json()["checks"] == {
        "startup": "ok",
        "database": "ok",
        "db": "failed",
        "cache": "failed",
    }
    assert "db down" not in r.text


def test_duplicate_readiness_check_refused(settings: Settings) -> None:
    app = create_app(settings)
    with pytest.raises(ValueError, match="already registered"):
        app.state.readiness.register("startup", lambda: True)


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong"},
        {"Authorization": "Basic dXNlcjpwYXNz"},
        {"Authorization": "Bearer "},
    ],
)
def test_api_refuses_missing_or_wrong_token(client: TestClient, headers: dict[str, str]) -> None:
    r = client.get("/api/v1/version", headers=headers)
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"


def test_api_accepts_token(client: TestClient, auth: dict[str, str]) -> None:
    r = client.get("/api/v1/version", headers=auth)
    assert r.status_code == 200
    assert r.json() == {"version": __version__, "commit": "unknown"}


def test_version_reports_build_commit(
    client: TestClient, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ACF_BUILD_COMMIT", "abc123def456")
    assert client.get("/api/v1/version", headers=auth).json()["commit"] == "abc123def456"


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_no_unauthenticated_schema_or_docs(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 404


def test_store_opened_at_startup_and_closed_after(settings: Settings) -> None:
    app = create_app(settings)
    with TestClient(app):
        assert app.state.store is not None
        assert (settings.data_dir / "factory.db").is_file()
    assert app.state.store is None


def test_readyz_fails_when_database_breaks(settings: Settings) -> None:
    app = create_app(settings)
    with TestClient(app) as c:
        store: Store = app.state.store
        store.close()
        (settings.data_dir / "factory.db").unlink()
        (settings.data_dir / "factory.db").write_bytes(b"not a database")
        r = c.get("/readyz")
    assert r.status_code == 503
    assert r.json()["checks"]["database"] == "failed"


def test_app_does_not_start_without_a_usable_store(settings: Settings) -> None:
    settings.data_dir.parent.mkdir(parents=True, exist_ok=True)
    settings.data_dir.write_text("a file, not a directory", encoding="utf-8")
    with pytest.raises(StoreError), TestClient(create_app(settings)):
        pass
