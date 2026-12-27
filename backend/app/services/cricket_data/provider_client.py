"""Async HTTP client for CricketData.org (formerly CricAPI) v1 free API."""

import asyncio
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import logging
from typing import Any

import httpx

from app.core.config import Settings, get_settings
from app.services.cricket_data.base import (
    CricketDataAuthError,
    CricketDataNotFoundError,
    CricketDataRateLimitError,
    CricketDataSyncDisabledError,
    CricketDataTimeoutError,
    CricketDataUnavailableError,
    ProviderListResponse,
    ProviderScorecardResponse,
)
from app.services.cricket_data.normalizer import (
    normalize_cricketdata_cricscore,
    normalize_cricketdata_match,
    normalize_cricketdata_scorecard,
    parse_quota,
    strip_sensitive_envelope,
)

logger = logging.getLogger(__name__)
# Prevent httpx/httpcore INFO logs from exposing '?apikey=' query strings.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


def _parse_retry_after(header_value: str | None) -> float | None:
    if not header_value:
        return None
    raw = header_value.strip()
    try:
        val = float(raw)
        return val if val >= 0 else None
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = (dt - datetime.now(timezone.utc)).total_seconds()
        return max(0.0, delta)
    except (TypeError, ValueError, OverflowError):
        return None


class CricketDataOrgClient:
    """Backend-only async client for CricketData.org v1 endpoints.

    Never logs API keys, query strings, request URLs containing apikey, or echoed
    apikey fields in JSON envelopes.
    """

    provider_name = "cricketdata"
    attribution = "Data powered by CricketData.org"

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        max_retries: int = 2,
        base_backoff_seconds: float = 0.5,
    ) -> None:
        self._transport = transport
        self._max_retries = max(0, max_retries)
        self._base_backoff_seconds = base_backoff_seconds

    @property
    def max_attempts(self) -> int:
        """Maximum outbound HTTP attempts a single logical provider call can perform."""
        return self._max_retries + 1

    async def _get_json_with_meta(
        self,
        endpoint: str,
        *,
        params: dict[str, Any] | None = None,
        settings: Settings | None = None,
        single_attempt: bool = False,
    ) -> tuple[dict[str, Any], int, int]:
        cfg = settings if settings is not None else get_settings()
        if not cfg.cricket_sync_enabled:
            raise CricketDataSyncDisabledError(
                "CricketData synchronization is currently paused (CRICKET_SYNC_ENABLED=false).",
                attempts_made=0,
                uncertain_attempts=0,
            )
        if cfg.cricket_data_api_key is None:
            raise CricketDataAuthError(
                "Cricket data API key is not configured.",
                attempts_made=0,
                uncertain_attempts=0,
            )

        api_key = cfg.cricket_data_api_key.get_secret_value()
        base_url = cfg.cricket_data_base_url.rstrip("/")
        url = f"{base_url}/{endpoint.lstrip('/')}"
        query = {"apikey": api_key, **(params or {})}
        timeout = httpx.Timeout(cfg.cricket_data_timeout_seconds)
        effective_max_retries = 0 if single_attempt else self._max_retries
        attempts_made = 0
        uncertain_attempts = 0

        for attempt in range(1, effective_max_retries + 2):
            # Recheck disabled flag before every outbound attempt (including retries).
            if not cfg.cricket_sync_enabled:
                raise CricketDataSyncDisabledError(
                    "CricketData synchronization is currently paused (CRICKET_SYNC_ENABLED=false).",
                    attempts_made=attempts_made,
                    uncertain_attempts=uncertain_attempts,
                )
            attempts_made += 1
            try:
                async with httpx.AsyncClient(timeout=timeout, transport=self._transport) as client:
                    response = await client.get(url, params=query, headers={"Accept": "application/json"})
            except httpx.TimeoutException as exc:
                # Any timeout may have reached CricketData; hold conservatively.
                uncertain_attempts += 1
                logger.warning("Cricket provider timeout (endpoint=%s, attempt=%d).", endpoint, attempt)
                if attempt <= effective_max_retries:
                    await asyncio.sleep(self._base_backoff_seconds * (2 ** (attempt - 1)))
                    continue
                raise CricketDataTimeoutError(
                    "Cricket data provider request timed out.",
                    attempts_made=attempts_made,
                    uncertain_attempts=uncertain_attempts,
                ) from None
            except httpx.ConnectError as exc:
                # TCP/TLS connect failed before sending HTTP request bytes.
                logger.warning("Cricket provider connect error (endpoint=%s, %s).", endpoint, type(exc).__name__)
                if attempt <= effective_max_retries:
                    await asyncio.sleep(self._base_backoff_seconds * (2 ** (attempt - 1)))
                    continue
                raise CricketDataUnavailableError(
                    "Cricket data provider is unreachable.",
                    attempts_made=attempts_made,
                    uncertain_attempts=uncertain_attempts,
                ) from None
            except httpx.HTTPError as exc:
                # Read/Write/protocol failures may occur after the request reached CricketData.
                uncertain_attempts += 1
                logger.warning("Cricket provider transport error (endpoint=%s, %s).", endpoint, type(exc).__name__)
                if attempt <= effective_max_retries:
                    await asyncio.sleep(self._base_backoff_seconds * (2 ** (attempt - 1)))
                    continue
                raise CricketDataUnavailableError(
                    "Cricket data provider is unreachable.",
                    attempts_made=attempts_made,
                    uncertain_attempts=uncertain_attempts,
                ) from None

            if response.status_code in {401, 403}:
                logger.warning("Cricket provider rejected authentication (status=%d).", response.status_code)
                raise CricketDataAuthError(
                    "Cricket data provider authentication failed.",
                    attempts_made=attempts_made,
                    uncertain_attempts=uncertain_attempts,
                )

            if response.status_code == 429:
                retry_after = _parse_retry_after(response.headers.get("Retry-After"))
                logger.warning("Cricket provider rate limit hit (endpoint=%s).", endpoint)
                raise CricketDataRateLimitError(
                    "Cricket data provider rate limit reached.",
                    retry_after_seconds=retry_after,
                    attempts_made=attempts_made,
                    uncertain_attempts=uncertain_attempts,
                )

            if response.status_code >= 500:
                # Server received request and may have billed quota before failing.
                uncertain_attempts += 1
                logger.warning(
                    "Cricket provider upstream error (endpoint=%s, status=%d, attempt=%d).",
                    endpoint,
                    response.status_code,
                    attempt,
                )
                if attempt <= effective_max_retries:
                    await asyncio.sleep(self._base_backoff_seconds * (2 ** (attempt - 1)))
                    continue
                raise CricketDataUnavailableError(
                    "Cricket data provider is temporarily unavailable.",
                    attempts_made=attempts_made,
                    uncertain_attempts=uncertain_attempts,
                )

            if response.status_code >= 400:
                logger.warning("Cricket provider rejected request (endpoint=%s, status=%d).", endpoint, response.status_code)
                raise CricketDataUnavailableError(
                    "Cricket data provider rejected the request.",
                    attempts_made=attempts_made,
                    uncertain_attempts=uncertain_attempts,
                )

            try:
                raw_json = response.json()
            except ValueError as exc:
                # HTTP 200 reached the provider; invalid body leaves billing ambiguous.
                uncertain_attempts += 1
                raise CricketDataUnavailableError(
                    "Cricket data provider returned invalid JSON.",
                    attempts_made=attempts_made,
                    uncertain_attempts=uncertain_attempts,
                ) from exc

            cleaned = strip_sensitive_envelope(raw_json)
            if not cleaned:
                uncertain_attempts += 1
                raise CricketDataUnavailableError(
                    "Cricket data provider returned an empty payload.",
                    attempts_made=attempts_made,
                    uncertain_attempts=uncertain_attempts,
                )

            # CricketData.org returns HTTP 200 with status="failure" for invalid keys or quota exhaustion.
            api_status = str(cleaned.get("status") or "").lower()
            if api_status == "failure":
                reason = str(cleaned.get("reason") or "").lower()
                if "limit" in reason or "blocked" in reason or "exceeded" in reason:
                    raise CricketDataRateLimitError(
                        "Cricket data provider daily quota exceeded.",
                        attempts_made=attempts_made,
                        uncertain_attempts=uncertain_attempts,
                    )
                if "key" in reason or "auth" in reason:
                    raise CricketDataAuthError(
                        "Cricket data provider authentication failed.",
                        attempts_made=attempts_made,
                        uncertain_attempts=uncertain_attempts,
                    )
                if "not found" in reason or "no scorecard" in reason or "invalid match" in reason:
                    # Provider processed (and may bill) the query even when no scorecard exists yet.
                    uncertain_attempts += 1
                    raise CricketDataNotFoundError(
                        "Cricket data provider scorecard not found.",
                        attempts_made=attempts_made,
                        uncertain_attempts=uncertain_attempts,
                    )
                uncertain_attempts += 1
                raise CricketDataUnavailableError(
                    "Cricket data provider reported failure.",
                    attempts_made=attempts_made,
                    uncertain_attempts=uncertain_attempts,
                )

            return cleaned, attempts_made, uncertain_attempts

        raise CricketDataUnavailableError(
            "Cricket data provider is unavailable.",
            attempts_made=attempts_made,
            uncertain_attempts=uncertain_attempts,
        )

    async def _get_json(
        self,
        endpoint: str,
        *,
        params: dict[str, Any] | None = None,
        settings: Settings | None = None,
    ) -> dict[str, Any]:
        cleaned, _attempts_made, _uncertain_attempts = await self._get_json_with_meta(
            endpoint,
            params=params,
            settings=settings,
        )
        return cleaned

    async def fetch_cric_score(
        self,
        *,
        settings: Settings | None = None,
        single_attempt: bool = False,
    ) -> ProviderListResponse:
        """Fetch comprehensive live/upcoming/recent matches from /cricScore in 1 hit."""
        payload, attempts_made, uncertain_attempts = await self._get_json_with_meta(
            "cricScore",
            settings=settings,
            single_attempt=single_attempt,
        )
        quota = parse_quota(payload)
        raw_items = payload.get("data")
        matches = []
        if isinstance(raw_items, list):
            for item in raw_items:
                norm = normalize_cricketdata_cricscore(item, provider=self.provider_name)
                if norm is not None:
                    matches.append(norm)
        return ProviderListResponse(
            matches=matches,
            quota=quota,
            attempts_made=attempts_made,
            uncertain_attempts=uncertain_attempts,
        )

    async def fetch_current_matches(
        self,
        *,
        settings: Settings | None = None,
        single_attempt: bool = False,
    ) -> ProviderListResponse:
        payload, attempts_made, uncertain_attempts = await self._get_json_with_meta(
            "currentMatches",
            params={"offset": 0},
            settings=settings,
            single_attempt=single_attempt,
        )
        quota = parse_quota(payload)
        raw_items = payload.get("data")
        matches = []
        if isinstance(raw_items, list):
            for item in raw_items:
                norm = normalize_cricketdata_match(
                    item,
                    provider=self.provider_name,
                    source_endpoint="currentMatches",
                )
                if norm is not None:
                    matches.append(norm)
        return ProviderListResponse(
            matches=matches,
            quota=quota,
            attempts_made=attempts_made,
            uncertain_attempts=uncertain_attempts,
        )

    async def fetch_fixtures(self, *, settings: Settings | None = None) -> ProviderListResponse:
        payload, attempts_made, uncertain_attempts = await self._get_json_with_meta(
            "matches",
            params={"offset": 0},
            settings=settings,
        )
        quota = parse_quota(payload)
        raw_items = payload.get("data")
        matches = []
        if isinstance(raw_items, list):
            for item in raw_items:
                norm = normalize_cricketdata_match(
                    item,
                    provider=self.provider_name,
                    source_endpoint="matches",
                )
                if norm is not None:
                    matches.append(norm)
        return ProviderListResponse(
            matches=matches,
            quota=quota,
            attempts_made=attempts_made,
            uncertain_attempts=uncertain_attempts,
        )

    async def fetch_match_scorecard(
        self,
        provider_match_id: str,
        *,
        settings: Settings | None = None,
        single_attempt: bool = False,
    ) -> ProviderScorecardResponse:
        payload, attempts_made, uncertain_attempts = await self._get_json_with_meta(
            "match_scorecard",
            params={"id": provider_match_id},
            settings=settings,
            single_attempt=single_attempt,
        )
        quota = parse_quota(payload)
        scorecard, match = normalize_cricketdata_scorecard(
            payload.get("data"),
            provider=self.provider_name,
            fallback_match_id=provider_match_id,
        )
        return ProviderScorecardResponse(
            scorecard=scorecard,
            match=match,
            quota=quota,
            attempts_made=attempts_made,
            uncertain_attempts=uncertain_attempts,
        )
