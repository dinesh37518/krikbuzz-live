"""Phase 10 platform endpoints: capabilities, series, teams, players, stats, rankings, news, videos, search & AI."""

import asyncio
import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import require_authenticated_user
from app.core.config import get_settings
from app.db.session import DatabaseUnavailableError, database_manager
from app.models.user import User
from app.schemas.auth import ErrorResponse
from app.schemas.platform import (
    HonestUnavailableResponse,
    PlatformAiAskRequest,
    PlatformAiAskResponse,
    PlatformCapabilitiesResponse,
    PlatformSearchResponse,
    PlayerListResponse,
    SeriesListResponse,
    SeriesSummarySchema,
    TeamListResponse,
    TeamSummarySchema,
)
from app.services.ai_match import ask_rate_limiter
from app.services.ask_match_retrieval import (
    _format_ist_display,
    retrieve_and_answer,
)
from app.services.cricket_data import cricket_data_sync_service
from app.services.cricket_data.platform_service import (
    get_platform_statistics,
    get_player_profile,
    get_series_detail,
    get_team_profile,
    global_platform_search,
    list_players,
    list_series,
    list_teams,
)
from app.services.cricket_data.player_media import load_player_photo_manifest
from app.services.cricket_data.registry import provider_registry
from app.services.gemini import GeminiError, gemini_client

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/platform", tags=["platform"])


@router.get(
    "/capabilities",
    response_model=PlatformCapabilitiesResponse,
    summary="Provider registry, capability matrix, conflict log, and coverage warnings",
)
def read_platform_capabilities() -> PlatformCapabilitiesResponse:
    return PlatformCapabilitiesResponse(
        capabilities=provider_registry.summary_capabilities(),
        providers=provider_registry.list_providers(),
        conflicts=provider_registry.list_conflicts(),
        coverage_warning=(
            "Only CricketData.org's free tier is currently connected. Ball-by-ball commentary, "
            "official ICC rankings, points tables, squads, career stats, licensed news, and "
            "licensed videos are marked unavailable honestly rather than fabricated."
        ),
    )


@router.get("/series", response_model=SeriesListResponse, summary="List synced real cricket series")
def read_series_list(
    category: str | None = Query(default=None, max_length=32),
    match_format: str | None = Query(default=None, alias="format", max_length=16),
    q: str | None = Query(default=None, max_length=120),
) -> SeriesListResponse:
    rows = list_series(
        cricket_data_sync_service,
        category=category,
        match_format=match_format,
        q=q,
        settings=get_settings(),
    )
    return SeriesListResponse(
        total=len(rows),
        series=[SeriesSummarySchema(**r) for r in rows],
    )


@router.get(
    "/series/{series_id}",
    summary="Get series overview, matches, venues, and cached stats",
    responses={status.HTTP_404_NOT_FOUND: {"model": ErrorResponse}},
)
def read_series_detail(series_id: str = Path(..., min_length=1, max_length=160)) -> dict[str, Any]:
    detail = get_series_detail(cricket_data_sync_service, series_id, settings=get_settings())
    if detail is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Series not found.")
    return detail


@router.get("/teams", response_model=TeamListResponse, summary="List teams derived from synced matches")
def read_teams_list(
    q: str | None = Query(default=None, max_length=120),
    include_directory: bool = Query(default=False),
) -> TeamListResponse:
    rows = list_teams(
        cricket_data_sync_service,
        q=q,
        include_directory=include_directory,
        settings=get_settings(),
    )
    return TeamListResponse(
        total=len(rows),
        teams=[TeamSummarySchema(**r) for r in rows],
        scope_note="Derived from currently synced provider matches only — not an exhaustive global team registry.",
    )


@router.get(
    "/teams/{team_id}",
    summary="Get team profile, matches, and observed players",
    responses={status.HTTP_404_NOT_FOUND: {"model": ErrorResponse}},
)
def read_team_profile(team_id: str = Path(..., min_length=1, max_length=120)) -> dict[str, Any]:
    profile = get_team_profile(cricket_data_sync_service, team_id, settings=get_settings())
    if profile is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Team not found.")
    return profile


@router.get("/players", response_model=PlayerListResponse, summary="List players seen in cached scorecards")
def read_players_list(q: str | None = Query(default=None, max_length=120)) -> PlayerListResponse:
    cfg = get_settings()
    items, cached_sc_count = list_players(cricket_data_sync_service, q=q, settings=cfg)
    return PlayerListResponse(
        total=len(items),
        cached_scorecards_count=cached_sc_count,
        players=items,
        note=(
            "Players and match figures reflect loaded match scorecards only — "
            "not complete career records."
        ),
    )


@router.get(
    "/players/{player_id}",
    summary="Get player profile derived from cached scorecards",
    responses={status.HTTP_404_NOT_FOUND: {"model": ErrorResponse}},
)
def read_player_profile(player_id: str = Path(..., min_length=1, max_length=120)) -> dict[str, Any]:
    profile = get_player_profile(cricket_data_sync_service, player_id, settings=get_settings())
    if profile is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Player not found in cached scorecards.",
        )
    return profile


@router.get("/player-photos", summary="Validated open-licensed player photograph manifest with attribution")
def read_player_photos() -> dict[str, Any]:
    photos = load_player_photo_manifest()
    return {
        "source": "Wikimedia Commons",
        "count": len(photos),
        "photos": photos,
    }


@router.get("/statistics", summary="Aggregated batting and bowling stats from cached scorecards")
def read_platform_statistics(
    match_format: str | None = Query(default=None, alias="format", max_length=16),
) -> dict[str, Any]:
    return get_platform_statistics(
        cricket_data_sync_service,
        match_format=match_format,
        settings=get_settings(),
    )


@router.get("/rankings", response_model=HonestUnavailableResponse, summary="Team and player rankings availability")
def read_platform_rankings() -> HonestUnavailableResponse:
    return HonestUnavailableResponse(
        available=False,
        items=[],
        reason=(
            "Official ICC team and player rankings are not provided by the currently connected "
            "CricketData.org free tier. Krikbuzz Live does not fabricate or scrape rankings."
        ),
        attribution=cricket_data_sync_service.provider.attribution,
    )


@router.get("/news", response_model=HonestUnavailableResponse, summary="Licensed cricket news availability")
def read_platform_news() -> HonestUnavailableResponse:
    return HonestUnavailableResponse(
        available=False,
        items=[],
        reason=(
            "No licensed cricket news API is currently connected. Krikbuzz Live does not scrape "
            "or copy copyrighted articles."
        ),
        attribution=None,
    )


@router.get("/videos", response_model=HonestUnavailableResponse, summary="Licensed cricket videos availability")
def read_platform_videos() -> HonestUnavailableResponse:
    return HonestUnavailableResponse(
        available=False,
        items=[],
        reason=(
            "No licensed cricket video API is currently connected. Krikbuzz Live does not download "
            "or redistribute copyrighted video content."
        ),
        attribution=None,
    )


@router.get(
    "/search",
    response_model=PlatformSearchResponse,
    summary="Unified cached search over matches, series, teams, and cached players",
)
def read_platform_search(
    q: str = Query(..., min_length=1, max_length=120),
    match_format: str | None = Query(default=None, alias="format", max_length=16),
    category: str | None = Query(default=None, max_length=32),
    match_status: str | None = Query(default=None, alias="status", max_length=32),
    page: int = Query(default=1, ge=1, le=200),
    page_size: int = Query(default=20, ge=1, le=100),
) -> PlatformSearchResponse:
    result = global_platform_search(
        cricket_data_sync_service,
        q=q,
        match_format=match_format,
        category=category,
        status=match_status,
        page=page,
        page_size=page_size,
        settings=get_settings(),
    )
    return PlatformSearchResponse(**result)


@router.post(
    "/ai/ask",
    response_model=PlatformAiAskResponse,
    summary="Ask Match AI grounded in retrieved match records, cached scorecards, and DB ledger",
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_429_TOO_MANY_REQUESTS: {"model": ErrorResponse},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ErrorResponse},
    },
)
async def ask_platform_ai(
    payload: PlatformAiAskRequest,
    current_user: User = Depends(require_authenticated_user),
) -> PlatformAiAskResponse:
    settings = get_settings()
    allowed = await ask_rate_limiter.allow(current_user.id, settings.ask_rate_limit_per_minute)
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many questions. Please try again in a minute.",
        )

    def _run_retrieval():
        try:
            with database_manager.create_session() as db:
                return retrieve_and_answer(
                    question=payload.question,
                    sync_service=cricket_data_sync_service,
                    settings=settings,
                    db=db,
                    match_id=payload.match_id,
                    series_id=payload.series_id,
                )
        except (DatabaseUnavailableError, SQLAlchemyError) as exc:
            logger.warning("Ask Match AI DB lookup unavailable (%s); using cache only.", type(exc).__name__)
            return retrieve_and_answer(
                question=payload.question,
                sync_service=cricket_data_sync_service,
                settings=settings,
                db=None,
                match_id=payload.match_id,
                series_id=payload.series_id,
            )

    outcome = await asyncio.to_thread(_run_retrieval)

    selected_payload: dict[str, Any] | None = None
    if outcome.selected_match is not None:
        rec = outcome.selected_match
        selected_payload = {
            "id": rec.id,
            "name": rec.name,
            "tournament_name": rec.tournament_name,
            "series_display_label": rec.series_display_label,
            "match_status": rec.match_status,
            "scheduled_at": rec.scheduled_at.isoformat() if rec.scheduled_at else None,
            "scheduled_has_time": rec.scheduled_has_time,
            "scheduled_display_ist": _format_ist_display(rec.scheduled_at, has_time=rec.scheduled_has_time),
            "source": rec.source,
            "scorecard_available": rec.scorecard_available,
            "provider_match_id": rec.provider_match_id,
            "is_stale": rec.is_stale,
            "freshness_status": rec.freshness_status,
        }

    # Ambiguous or insufficient-data responses return honestly without invoking Gemini or guessing.
    if outcome.response_status != "answered" or not outcome.can_use_gemini_phrasing:
        return PlatformAiAskResponse(
            answer=outcome.deterministic_answer,
            grounded_records_used=outcome.grounded_records_used,
            attribution=outcome.attribution,
            response_status=outcome.response_status,
            selected_match=selected_payload,
            candidate_matches=outcome.candidate_matches,
            supporting_facts=outcome.supporting_facts,
            unavailable_details=outcome.unavailable_details,
            retrieval_summary={
                "provider_matches_searched": outcome.provider_matches_searched,
                "db_matches_searched": outcome.db_matches_searched,
                "scorecards_checked": outcome.scorecards_checked,
                "used_ball_records": outcome.used_ball_records,
                "generation_mode": "deterministic",
            },
        )

    final_answer = outcome.deterministic_answer
    generation_mode = "deterministic"

    # Gemini is strictly a phrasing layer over backend-verified deterministic facts.
    # Missing key or Gemini outage never blocks deterministic answers.
    if settings.gemini_api_key is not None:
        system_instruction = (
            "You are Krikbuzz Live's grounded cricket analyst. Rewrite ONLY the VERIFIED_FACTS "
            "below into a clear, natural, concise plain-text answer (1 to 3 sentences). "
            "Never alter any number, score, margin, player name, team name, or date. "
            "Never add facts, rankings, weather, or guesses outside VERIFIED_FACTS. "
            "If UNAVAILABLE_DETAILS is non-empty, mention briefly what is unavailable."
        )
        verified_bundle = {
            "selected_match": selected_payload,
            "verified_answer": outcome.deterministic_answer,
            "verified_facts": outcome.supporting_facts,
            "unavailable_details": outcome.unavailable_details,
        }
        user_prompt = (
            f"VERIFIED_FACTS={json.dumps(verified_bundle, ensure_ascii=False)}\n"
            f"QUESTION={payload.question.strip()}"
        )
        try:
            phrased, _model = await gemini_client.generate_text(
                system_instruction=system_instruction,
                user_prompt=user_prompt,
                max_output_tokens=260,
                temperature=0.1,
                settings=settings,
            )
            cleaned_phrased = " ".join(phrased.split()).strip()
            secret_val = settings.gemini_api_key.get_secret_value()
            if cleaned_phrased and (not secret_val or secret_val not in cleaned_phrased):
                final_answer = cleaned_phrased
                generation_mode = "gemini_grounded"
            else:
                generation_mode = "deterministic_fallback"
        except GeminiError as exc:
            logger.warning(
                "Platform Ask AI Gemini phrasing failed (%s); returning deterministic answer.",
                exc.category,
            )
            generation_mode = "deterministic_fallback"

    return PlatformAiAskResponse(
        answer=final_answer,
        grounded_records_used=outcome.grounded_records_used,
        attribution=outcome.attribution,
        response_status=outcome.response_status,
        selected_match=selected_payload,
        candidate_matches=outcome.candidate_matches,
        supporting_facts=outcome.supporting_facts,
        unavailable_details=outcome.unavailable_details,
        retrieval_summary={
            "provider_matches_searched": outcome.provider_matches_searched,
            "db_matches_searched": outcome.db_matches_searched,
            "scorecards_checked": outcome.scorecards_checked,
            "used_ball_records": outcome.used_ball_records,
            "generation_mode": generation_mode,
        },
    )
