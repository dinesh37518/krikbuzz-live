"""Provider-independent registry, capability matrix, conflict detection, and provenance mapping."""

from dataclasses import asdict, dataclass
from typing import Any

from app.services.cricket_data.base import ExternalMatch


@dataclass(frozen=True)
class ProviderCapabilities:
    """Explicit truthful feature matrix for a connected data source."""

    matches: bool = False
    live_scores: bool = False
    upcoming_fixtures: bool = False
    completed_results: bool = False
    scorecards: bool = False
    series: bool = False
    points_table: bool = False
    squads: bool = False
    teams: bool = False
    players_from_scorecards: bool = False
    career_player_stats: bool = False
    official_rankings: bool = False
    ball_by_ball_commentary: bool = False
    news: bool = False
    videos: bool = False


@dataclass(frozen=True)
class ProviderDescriptor:
    """Registered provider metadata without secrets."""

    id: str
    display_name: str
    tier: str
    attribution: str
    coverage_note: str
    capabilities: ProviderCapabilities
    quota_note: str


@dataclass(frozen=True)
class ConflictRecord:
    """Tracks conflicting status or score claims across feeds for the same match identity."""

    match_id: str
    existing_endpoint: str | None
    incoming_endpoint: str | None
    existing_status: str
    incoming_status: str
    resolution: str


def build_canonical_match_identity(provider: str, provider_match_id: str) -> str:
    """Produce a stable, collision-resistant match identity strictly separate from 'demo'."""
    safe_provider = provider.strip().lower()
    safe_id = provider_match_id.strip()
    if safe_id == "demo" and safe_provider == "demo":
        raise ValueError("External provider identities cannot collide with 'demo'.")
    return f"{safe_provider}:{safe_id}"


def detect_match_conflict(existing: ExternalMatch, incoming: ExternalMatch) -> ConflictRecord | None:
    """Detect contradictory statuses between provider payloads for auditing."""
    if existing.match_status == incoming.match_status:
        return None
    existing_terminal = existing.match_status in {"completed", "abandoned", "postponed"}
    incoming_terminal = incoming.match_status in {"completed", "abandoned", "postponed"}
    if existing_terminal and not incoming_terminal:
        return ConflictRecord(
            match_id=existing.id,
            existing_endpoint=existing.source_endpoint,
            incoming_endpoint=incoming.source_endpoint,
            existing_status=existing.match_status,
            incoming_status=incoming.match_status,
            resolution="retained_terminal_state",
        )
    if existing.status_confidence == "verified" and incoming.status_confidence == "unverified":
        return ConflictRecord(
            match_id=existing.id,
            existing_endpoint=existing.source_endpoint,
            incoming_endpoint=incoming.source_endpoint,
            existing_status=existing.match_status,
            incoming_status=incoming.match_status,
            resolution="retained_verified_state",
        )
    return None


class ProviderRegistry:
    """Registry enabling multiple licensed cricket, news, and video adapters later."""

    def __init__(self) -> None:
        self._providers: dict[str, ProviderDescriptor] = {}
        self._conflicts: list[ConflictRecord] = []

    def register(self, descriptor: ProviderDescriptor) -> None:
        self._providers[descriptor.id] = descriptor

    def record_conflict(self, conflict: ConflictRecord) -> None:
        self._conflicts.append(conflict)
        if len(self._conflicts) > 100:
            self._conflicts = self._conflicts[-100:]

    def list_providers(self) -> list[dict[str, Any]]:
        return [asdict(p) for p in self._providers.values()]

    def list_conflicts(self) -> list[dict[str, Any]]:
        return [asdict(c) for c in self._conflicts]

    def summary_capabilities(self) -> dict[str, bool]:
        merged: dict[str, bool] = {f: False for f in ProviderCapabilities.__dataclass_fields__}
        for p in self._providers.values():
            caps = asdict(p.capabilities)
            for k, v in caps.items():
                if v:
                    merged[k] = True
        return merged


provider_registry = ProviderRegistry()
provider_registry.register(
    ProviderDescriptor(
        id="cricketdata",
        display_name="CricketData.org (CricAPI)",
        tier="Lifetime Free Tier ($0/mo)",
        attribution="Data powered by CricketData.org",
        coverage_note=(
            "Single free provider connected. Covers current/recent/upcoming matches returned by "
            "/cricScore and /matches, plus quota-guarded scorecards. Does NOT guarantee complete "
            "worldwide domestic, associate, or women's coverage."
        ),
        quota_note=(
            "100 hits/day. /cricScore returns ~228 rows in 1 hit; uncached /match_scorecard costs "
            "10 hits and is protected by a quota guard and single-flight lock."
        ),
        capabilities=ProviderCapabilities(
            matches=True,
            live_scores=True,
            upcoming_fixtures=True,
            completed_results=True,
            scorecards=True,
            series=True,
            points_table=False,
            squads=False,
            teams=True,
            players_from_scorecards=True,
            career_player_stats=False,
            official_rankings=False,
            ball_by_ball_commentary=False,
            news=False,
            videos=False,
        ),
    )
)
