"""Provider-independent global cricket data integration layer."""

from app.services.cricket_data.base import (
    CricketDataAuthError,
    CricketDataError,
    CricketDataProvider,
    CricketDataRateLimitError,
    CricketDataTimeoutError,
    CricketDataUnavailableError,
    ExternalBattingEntry,
    ExternalBowlingEntry,
    ExternalFallOfWicket,
    ExternalInningsScore,
    ExternalMatch,
    ExternalMatchScorecard,
    ExternalScorecardInnings,
    ExternalTeam,
    ProviderQuotaInfo,
    ProviderStatusSnapshot,
)
from app.services.cricket_data.cache_service import CricketDataCacheService
from app.services.cricket_data.provider_client import CricketDataOrgClient
from app.services.cricket_data.sportscore_client import SportScoreClient
from app.services.cricket_data.sync_service import (
    CricketDataSyncService,
    cricket_data_sync_service,
)

__all__ = [
    "CricketDataAuthError",
    "CricketDataCacheService",
    "CricketDataError",
    "CricketDataOrgClient",
    "CricketDataProvider",
    "CricketDataRateLimitError",
    "CricketDataSyncService",
    "CricketDataTimeoutError",
    "CricketDataUnavailableError",
    "ExternalBattingEntry",
    "ExternalBowlingEntry",
    "ExternalFallOfWicket",
    "ExternalInningsScore",
    "ExternalMatch",
    "ExternalMatchScorecard",
    "ExternalScorecardInnings",
    "ExternalTeam",
    "ProviderQuotaInfo",
    "ProviderStatusSnapshot",
    "SportScoreClient",
    "cricket_data_sync_service",
]
