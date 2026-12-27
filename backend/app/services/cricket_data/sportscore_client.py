"""Async HTTP client for SportScore's free public cricket API v1 (no API key required).

Attribution requirement:
Every page displaying SportScore data MUST show a visible hyperlink reading
"Powered by SportScore" pointing to https://sportscore.com/.
"""

import asyncio
from datetime import datetime, timezone
import logging
from typing import Any

import httpx

from app.core.config import Settings, get_settings
from app.services.cricket_data.base import (
    CricketDataNotFoundError,
    CricketDataRateLimitError,
    CricketDataSyncDisabledError,
    CricketDataTimeoutError,
    CricketDataUnavailableError,
    ProviderListResponse,
    ProviderQuotaInfo,
    ProviderScorecardResponse,
)
from app.services.cricket_data.provider_client import _parse_retry_after
from app.services.cricket_data.sportscore_normalizer import (
    SPORTSCORE_ATTRIBUTION,
    extract_sportscore_slug,
    normalize_sportscore_match,
    normalize_sportscore_scorecard,
)

logger = logging.getLogger(__name__)


class SportScoreClient:
    """Backend-only async adapter for https://sportscore.com public cricket JSON endpoints."""

    provider_name = "sportscore"
    attribution = SPORTSCORE_ATTRIBUTION

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        max_retries: int = 1,
        base_backoff_seconds: float = 0.5,
    ) -> None:
        self._transport = transport
        self._max_retries = max(0, max_retries)
        self._base_backoff_seconds = base_backoff_seconds

    @property
    def max_attempts(self) -> int:
        return self._max_retries + 1

    async def _get_json(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        settings: Settings | None = None,
        single_attempt: bool = False,
    ) -> tuple[dict[str, Any], int, int]:
        cfg = settings if settings is not None else get_settings()
        if not cfg.cricket_sync_enabled:
            raise CricketDataSyncDisabledError(
                "SportScore synchronization is currently paused (CRICKET_SYNC_ENABLED=false).",
                attempts_made=0,
                uncertain_attempts=0,
            )

        base_url = cfg.sportscore_base_url.rstrip("/")
        url = f"{base_url}/{path.lstrip('/')}"
        headers = {
            "User-Agent": cfg.sportscore_user_agent,
            "Accept": "application/json",
        }
        timeout = httpx.Timeout(cfg.sportscore_timeout_seconds)
        effective_max_retries = 0 if single_attempt else self._max_retries
        attempts_made = 0
        uncertain_attempts = 0

        for attempt in range(1, effective_max_retries + 2):
            if not cfg.cricket_sync_enabled:
                raise CricketDataSyncDisabledError(
                    "SportScore synchronization is currently paused (CRICKET_SYNC_ENABLED=false).",
                    attempts_made=attempts_made,
                    uncertain_attempts=uncertain_attempts,
                )
            attempts_made += 1
            try:
                async with httpx.AsyncClient(
                    timeout=timeout,
                    transport=self._transport,
                    follow_redirects=True,
                ) as client:
                    response = await client.get(url, params=params, headers=headers)
            except httpx.TimeoutException:
                uncertain_attempts += 1
                logger.warning("SportScore timeout (path=%s, attempt=%d).", path, attempt)
                if attempt <= effective_max_retries:
                    await asyncio.sleep(self._base_backoff_seconds * (2 ** (attempt - 1)))
                    continue
                raise CricketDataTimeoutError(
                    "SportScore request timed out.",
                    attempts_made=attempts_made,
                    uncertain_attempts=uncertain_attempts,
                ) from None
            except httpx.ConnectError as exc:
                logger.warning("SportScore connect error (path=%s, %s).", path, type(exc).__name__)
                if attempt <= effective_max_retries:
                    await asyncio.sleep(self._base_backoff_seconds * (2 ** (attempt - 1)))
                    continue
                raise CricketDataUnavailableError(
                    "SportScore is unreachable.",
                    attempts_made=attempts_made,
                    uncertain_attempts=uncertain_attempts,
                ) from None
            except httpx.HTTPError as exc:
                uncertain_attempts += 1
                logger.warning("SportScore transport error (path=%s, %s).", path, type(exc).__name__)
                if attempt <= effective_max_retries:
                    await asyncio.sleep(self._base_backoff_seconds * (2 ** (attempt - 1)))
                    continue
                raise CricketDataUnavailableError(
                    "SportScore is unreachable.",
                    attempts_made=attempts_made,
                    uncertain_attempts=uncertain_attempts,
                ) from None

            if response.status_code == 404:
                raise CricketDataNotFoundError(
                    "SportScore match was not found.",
                    attempts_made=attempts_made,
                    uncertain_attempts=0,
                )
            if response.status_code == 429:
                retry_after = _parse_retry_after(response.headers.get("Retry-After"))
                logger.warning("SportScore rate limit hit (path=%s).", path)
                raise CricketDataRateLimitError(
                    "SportScore rate limit reached.",
                    retry_after_seconds=retry_after,
                    attempts_made=attempts_made,
                    uncertain_attempts=0,
                )
            if response.status_code >= 500:
                uncertain_attempts += 1
                logger.warning("SportScore upstream error (path=%s, status=%d).", path, response.status_code)
                if attempt <= effective_max_retries:
                    await asyncio.sleep(self._base_backoff_seconds * (2 ** (attempt - 1)))
                    continue
                raise CricketDataUnavailableError(
                    "SportScore is temporarily unavailable.",
                    attempts_made=attempts_made,
                    uncertain_attempts=uncertain_attempts,
                )
            if response.status_code >= 400:
                logger.warning("SportScore rejected request (path=%s, status=%d).", path, response.status_code)
                raise CricketDataUnavailableError(
                    "SportScore rejected the request.",
                    attempts_made=attempts_made,
                    uncertain_attempts=0,
                )

            try:
                payload = response.json()
            except ValueError:
                raise CricketDataUnavailableError(
                    "SportScore returned invalid JSON.",
                    attempts_made=attempts_made,
                    uncertain_attempts=uncertain_attempts,
                ) from None

            if not isinstance(payload, dict):
                raise CricketDataUnavailableError(
                    "SportScore returned an unexpected JSON shape.",
                    attempts_made=attempts_made,
                    uncertain_attempts=uncertain_attempts,
                )
            return payload, attempts_made, uncertain_attempts

        raise CricketDataUnavailableError(
            "SportScore is unavailable.",
            attempts_made=attempts_made,
            uncertain_attempts=uncertain_attempts,
        )

    async def fetch_current_matches(
        self,
        *,
        settings: Settings | None = None,
        single_attempt: bool = False,
    ) -> ProviderListResponse:
        """Fetch live cricket matches from GET /api/v1/cricket/live/ (~60s cache)."""
        payload, attempts_made, uncertain_attempts = await self._get_json(
            "/api/v1/cricket/live/",
            settings=settings,
            single_attempt=single_attempt,
        )
        now_utc = datetime.now(timezone.utc)
        raw_matches = payload.get("matches")
        matches = []
        if isinstance(raw_matches, list):
            for item in raw_matches:
                norm = normalize_sportscore_match(
                    item,
                    provider=self.provider_name,
                    source_endpoint="sportscore_live",
                    fetched_at=now_utc,
                )
                if norm is not None:
                    matches.append(norm)
        # SportScore does not return per-request quota headers or hitsToday counters.
        return ProviderListResponse(
            matches=matches,
            quota=ProviderQuotaInfo(hits_today=None, hits_limit=None),
            attempts_made=attempts_made,
            uncertain_attempts=uncertain_attempts,
        )

    async def fetch_fixtures(
        self,
        *,
        settings: Settings | None = None,
        date_iso: str | None = None,
        single_attempt: bool = False,
    ) -> ProviderListResponse:
        """Fetch fixtures from GET /api/v1/fixtures/?sport=cricket&date=YYYY-MM-DD (~60s cache)."""
        target_date = date_iso or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        payload, attempts_made, uncertain_attempts = await self._get_json(
            "/api/v1/fixtures/",
            params={"sport": "cricket", "date": target_date},
            settings=settings,
            single_attempt=single_attempt,
        )
        now_utc = datetime.now(timezone.utc)
        raw_matches = payload.get("matches")
        matches = []
        if isinstance(raw_matches, list):
            for item in raw_matches:
                norm = normalize_sportscore_match(
                    item,
                    provider=self.provider_name,
                    source_endpoint="sportscore_fixtures",
                    fetched_at=now_utc,
                )
                if norm is not None:
                    matches.append(norm)
        return ProviderListResponse(
            matches=matches,
            quota=ProviderQuotaInfo(hits_today=None, hits_limit=None),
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
        """Fetch match detail + scorecard/commentary from GET /api/v1/match/?sport=cricket&slug=..."""
        slug = extract_sportscore_slug(provider_match_id)
        if slug is None:
            raise CricketDataNotFoundError(
                "Invalid SportScore match slug.",
                attempts_made=0,
                uncertain_attempts=0,
            )
        payload, attempts_made, uncertain_attempts = await self._get_json(
            "/api/v1/match/",
            params={"sport": "cricket", "slug": slug},
            settings=settings,
            single_attempt=single_attempt,
        )
        scorecard, match = normalize_sportscore_scorecard(
            payload,
            fallback_slug=slug,
            provider=self.provider_name,
            fetched_at=datetime.now(timezone.utc),
        )
        return ProviderScorecardResponse(
            scorecard=scorecard,
            match=match,
            quota=ProviderQuotaInfo(hits_today=None, hits_limit=None),
            attempts_made=attempts_made,
            uncertain_attempts=uncertain_attempts,
        )

    async def search(
        self,
        query: str,
        *,
        settings: Settings | None = None,
    ) -> dict[str, Any]:
        """Search SportScore teams and competitions (GET /api/v1/search/?sport=cricket&q=...)."""
        cleaned = (query or "").strip()
        if not cleaned:
            return {"sport": "cricket", "query": "", "teams": [], "competitions": []}
        payload, _attempts, _unc = await self._get_json(
            "/api/v1/search/",
            params={"sport": "cricket", "q": cleaned},
            settings=settings,
            single_attempt=True,
        )
        return {
            "sport": "cricket",
            "query": cleaned,
            "teams": payload.get("teams") if isinstance(payload.get("teams"), list) else [],
            "competitions": (
                payload.get("competitions") if isinstance(payload.get("competitions"), list) else []
            ),
        }
