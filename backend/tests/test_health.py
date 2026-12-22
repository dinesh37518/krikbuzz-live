"""Foundation tests for the FastAPI entry point, health route, and settings."""

from unittest.mock import patch

from fastapi.testclient import TestClient

from app.core.config import Settings, get_settings
from app.main import app


def test_root_returns_service_metadata() -> None:
    client = TestClient(app)
    response = client.get("/")

    assert response.status_code == 200
    payload = response.json()
    assert payload["service"] == "Krikbuzz Live API"
    assert payload["status"] == "ok"
    assert payload["health"] == "/api/v1/health"


def test_health_reports_database_not_configured_by_default(monkeypatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("REDIS_URL", raising=False)
    isolated_settings = Settings(_env_file=None)
    get_settings.cache_clear()
    try:
        with patch("app.api.health.get_settings", return_value=isolated_settings):
            client = TestClient(app)
            response = client.get("/api/v1/health")
    finally:
        get_settings.cache_clear()

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "Krikbuzz Live API",
        "environment": "development",
        "database": "not_configured",
        "redis": "not_configured",
    }


def test_cors_allows_configured_frontend_origin() -> None:
    client = TestClient(app)
    response = client.options(
        "/api/v1/health",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        },
    )

    assert response.status_code == 200
    assert response.headers.get("access-control-allow-origin") == "http://localhost:5173"


def test_settings_parses_comma_separated_cors_origins() -> None:
    settings = Settings(
        _env_file=None,
        cors_origins="http://localhost:5173, https://krikbuzz-live.vercel.app ",
    )

    assert settings.cors_origins_list == [
        "http://localhost:5173",
        "https://krikbuzz-live.vercel.app",
    ]
