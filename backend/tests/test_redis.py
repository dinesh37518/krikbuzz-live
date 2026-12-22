"""Unit tests for Upstash Redis configuration, lifecycle, and safe error handling."""

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from app.core.config import Settings, format_safe_redis_endpoint, get_settings
from app.core.redis import RedisManager
from app.main import app

SAMPLE_TOKEN = "test_secret_token_never_log"
SAMPLE_REDIS_URL = f"rediss://default:{SAMPLE_TOKEN}@example.upstash.io:6379"


def test_redis_config_accepts_valid_rediss_url_and_masks_secret() -> None:
    settings = Settings(_env_file=None, redis_url=SAMPLE_REDIS_URL)

    assert settings.is_redis_configured is True
    assert settings.redis_url is not None
    assert settings.redis_url.get_secret_value() == SAMPLE_REDIS_URL
    assert SAMPLE_TOKEN not in repr(settings)
    assert SAMPLE_TOKEN not in str(settings.model_dump())


@pytest.mark.parametrize("raw_value", [None, "", "   "])
def test_redis_config_treats_missing_or_blank_url_as_none(raw_value: str | None) -> None:
    settings = Settings(_env_file=None, redis_url=raw_value)

    assert settings.redis_url is None
    assert settings.is_redis_configured is False


@pytest.mark.parametrize(
    "invalid_url",
    [
        f"redis://default:{SAMPLE_TOKEN}@example.upstash.io:6379",
        f"https://default:{SAMPLE_TOKEN}@example.upstash.io:6379",
        "rediss://",
        f"rediss://default:{SAMPLE_TOKEN}@example.upstash.io:invalid",
    ],
)
def test_redis_config_rejects_invalid_or_non_tls_urls_without_leaking_secret(
    invalid_url: str,
) -> None:
    with pytest.raises(ValidationError) as exc_info:
        Settings(_env_file=None, redis_url=invalid_url)

    assert SAMPLE_TOKEN not in str(exc_info.value)


def test_redis_config_rejects_non_positive_timeouts() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, redis_connect_timeout_seconds=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, redis_socket_timeout_seconds=-1)


def test_format_safe_redis_endpoint_strips_credentials() -> None:
    endpoint = format_safe_redis_endpoint(f"{SAMPLE_REDIS_URL}/0?ssl=true")

    assert endpoint == "example.upstash.io:6379"
    assert SAMPLE_TOKEN not in endpoint
    assert "default" not in endpoint


def test_connect_missing_redis_url_stays_not_configured() -> None:
    factory = MagicMock()
    manager = RedisManager(client_factory=factory)
    settings = Settings(_env_file=None, redis_url=None)

    connected = asyncio.run(manager.connect(settings))

    assert connected is False
    assert manager.client is None
    assert manager.is_connected is False
    assert manager.status == "not_configured"
    factory.assert_not_called()


def test_connect_success_with_mocked_client(caplog: pytest.LogCaptureFixture) -> None:
    mock_client = AsyncMock()
    mock_client.ping.return_value = True
    factory = MagicMock(return_value=mock_client)
    manager = RedisManager(client_factory=factory)
    settings = Settings(
        _env_file=None,
        redis_url=SAMPLE_REDIS_URL,
        redis_connect_timeout_seconds=3.5,
        redis_socket_timeout_seconds=4.5,
    )

    with caplog.at_level(logging.INFO, logger="app.core.redis"):
        connected = asyncio.run(manager.connect(settings))

    assert connected is True
    assert manager.is_connected is True
    assert manager.status == "connected"
    assert manager.client is mock_client
    factory.assert_called_once_with(
        SAMPLE_REDIS_URL,
        decode_responses=True,
        socket_connect_timeout=3.5,
        socket_timeout=4.5,
        health_check_interval=30,
        retry_on_timeout=True,
    )
    mock_client.ping.assert_awaited_once()
    assert SAMPLE_TOKEN not in caplog.text
    assert "example.upstash.io:6379" in caplog.text


def test_connect_failure_closes_client_and_masks_secret_in_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    mock_client = AsyncMock()
    mock_client.ping.side_effect = RedisConnectionError(
        f"Could not connect to {SAMPLE_REDIS_URL}"
    )
    factory = MagicMock(return_value=mock_client)
    manager = RedisManager(client_factory=factory)
    settings = Settings(_env_file=None, redis_url=SAMPLE_REDIS_URL)

    with caplog.at_level(logging.WARNING, logger="app.core.redis"):
        connected = asyncio.run(manager.connect(settings))

    assert connected is False
    assert manager.is_connected is False
    assert manager.client is None
    assert manager.status == "disconnected"
    mock_client.aclose.assert_awaited_once()
    assert SAMPLE_TOKEN not in caplog.text
    assert "ConnectionError" in caplog.text


def test_ping_updates_status_when_connection_drops() -> None:
    mock_client = AsyncMock()
    mock_client.ping.side_effect = [True, RedisTimeoutError("timed out")]
    manager = RedisManager(client_factory=MagicMock(return_value=mock_client))
    settings = Settings(_env_file=None, redis_url=SAMPLE_REDIS_URL)

    assert asyncio.run(manager.connect(settings)) is True
    assert asyncio.run(manager.ping()) is False
    assert manager.is_connected is False
    assert manager.status == "disconnected"


def test_close_shuts_down_client_cleanly_and_is_idempotent() -> None:
    mock_client = AsyncMock()
    mock_client.ping.return_value = True
    manager = RedisManager(client_factory=MagicMock(return_value=mock_client))
    settings = Settings(_env_file=None, redis_url=SAMPLE_REDIS_URL)

    asyncio.run(manager.connect(settings))
    asyncio.run(manager.close())
    asyncio.run(manager.close())

    assert manager.client is None
    assert manager.is_connected is False
    assert manager.status == "disconnected"
    mock_client.aclose.assert_awaited_once()


def test_health_reports_configured_unverified_before_lifespan(monkeypatch) -> None:
    monkeypatch.setenv("REDIS_URL", SAMPLE_REDIS_URL)
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        response = client.get("/api/v1/health")
    finally:
        get_settings.cache_clear()

    assert response.status_code == 200
    assert response.json()["redis"] == "configured_unverified"
    assert SAMPLE_TOKEN not in response.text


def test_lifespan_runs_redis_connect_and_close(monkeypatch) -> None:
    monkeypatch.delenv("REDIS_URL", raising=False)
    get_settings.cache_clear()
    connect_mock = AsyncMock(return_value=False)
    close_mock = AsyncMock()
    try:
        with (
            patch("app.main.redis_manager.connect", connect_mock),
            patch("app.main.redis_manager.close", close_mock),
        ):
            with TestClient(app) as client:
                response = client.get("/api/v1/health")
                assert response.status_code == 200
                assert response.json()["redis"] == "not_configured"
    finally:
        get_settings.cache_clear()

    connect_mock.assert_awaited_once()
    close_mock.assert_awaited_once()
