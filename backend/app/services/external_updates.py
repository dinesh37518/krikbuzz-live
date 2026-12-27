"""Deduplicated factual score/status snapshot updates for external matches.

Strictly distinct from genuine ball-by-ball delivery commentary:
- Never fabricates deliveries, batters, bowlers, shots, or ball numbers.
- Always produces a deterministic factual headline strictly from persisted match data.
- Optional non-blocking Gemini phrasing summarizes only the persisted snapshot JSON and
  leaves ai_commentary NULL on any error or when GEMINI_API_KEY is unset.
- Gracefully supports pre-migration 0012 operation via a read-only current_snapshot fallback.
"""

import asyncio
from datetime import datetime, timezone
import hashlib
import json
import logging
import threading
from typing import Any
import weakref

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.session import DatabaseUnavailableError, database_manager
from app.schemas.cricket_data import (
    ExternalMatchUpdateItemSchema,
    ExternalMatchUpdatesResponse,
)
from app.services.cricket_data.base import ExternalMatch
from app.services.gemini import GeminiClient, GeminiError, gemini_client

logger = logging.getLogger(__name__)

_UPDATES_SCHEMA_LOCK = threading.Lock()
_UPDATES_SCHEMA_CACHE: weakref.WeakKeyDictionary[Any, bool] = weakref.WeakKeyDictionary()
_UPDATES_TABLE_SQL = text("SELECT to_regclass('public.external_match_updates') IS NOT NULL")

_MAX_AI_UPDATES_PER_SYNC = 3
_AI_BG_TASKS: set[asyncio.Task[None]] = set()

_SNAPSHOT_AI_SYSTEM_INSTRUCTION = (
    "You write ONE concise factual cricket match-status update sentence (max 22 words) "
    "strictly from the data in USER_DATA_JSON. "
    "DO NOT invent ball numbers, deliveries, shots, boundaries, batter names, bowler names, "
    "dismissals, venues, or reasons not present in USER_DATA_JSON. "
    "If the score has only totals and status text, summarize only those exact numbers and status."
)


def _invalidate_updates_schema_cache(engine: Any | None = None) -> None:
    with _UPDATES_SCHEMA_LOCK:
        if engine is None:
            _UPDATES_SCHEMA_CACHE.clear()
            return
        try:
            _UPDATES_SCHEMA_CACHE.pop(engine, None)
        except TypeError:
            pass


database_manager.register_dispose_hook(_invalidate_updates_schema_cache)


def external_updates_table_exists(db: Session) -> bool:
    """Detect migration 0012 public.external_match_updates once per engine (positive-only cache)."""
    engine: Any | None = None
    get_bind = getattr(db, "get_bind", None)
    if callable(get_bind):
        try:
            bind = get_bind()
            candidate = getattr(bind, "engine", bind) if bind is not None else None
            if candidate is not None:
                weakref.ref(candidate)
                engine = candidate
        except Exception:
            engine = None

    if engine is not None:
        with _UPDATES_SCHEMA_LOCK:
            if _UPDATES_SCHEMA_CACHE.get(engine) is True:
                return True

    exists = bool(db.execute(_UPDATES_TABLE_SQL).scalar())
    if exists and engine is not None:
        with _UPDATES_SCHEMA_LOCK:
            _UPDATES_SCHEMA_CACHE[engine] = True
    return exists


def _score_list_payload(match: ExternalMatch) -> list[dict[str, Any]]:
    return [
        {
            "inning": s.inning.strip(),
            "runs": s.runs,
            "wickets": s.wickets,
            "overs": s.overs.strip() if isinstance(s.overs, str) and s.overs.strip() else None,
        }
        for s in match.scores
    ]


def build_update_fingerprint(match: ExternalMatch) -> str:
    """Compute a deterministic SHA-256 fingerprint for meaningful score/status snapshot changes."""
    canonical = {
        "match_status": match.match_status,
        "status_text": (match.status_text or "").strip(),
        "scores": _score_list_payload(match),
        "result_summary": (match.result_summary or "").strip(),
        "winner": (match.winner or "").strip(),
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _format_innings_score(inning: str, runs: int | None, wickets: int | None, overs: str | None) -> str:
    if runs is None:
        return inning
    wkt_part = f"/{wickets}" if wickets is not None else ""
    ov_part = f" ({overs} ov)" if overs else ""
    return f"{inning}: {runs}{wkt_part}{ov_part}"


def build_factual_update(
    match: ExternalMatch,
    prev_match: ExternalMatch | None = None,
) -> tuple[str, str, str | None, str | None]:
    """Return (update_kind, headline_text, innings_label, score_summary) strictly from match data."""
    scores_payload = _score_list_payload(match)
    latest_score = scores_payload[-1] if scores_payload else None
    innings_label = latest_score["inning"] if latest_score else None
    score_parts = [
        _format_innings_score(s["inning"], s["runs"], s["wickets"], s["overs"])
        for s in scores_payload
        if s["runs"] is not None
    ]
    score_summary = " · ".join(score_parts) if score_parts else None

    if match.match_status in {"completed", "abandoned"} and (match.result_summary or match.status_text):
        update_kind = "result"
    elif prev_match is not None and prev_match.match_status != match.match_status:
        update_kind = "status_change"
    elif prev_match is not None and len(prev_match.scores) != len(match.scores):
        update_kind = "innings_change"
    else:
        update_kind = "snapshot"

    status_note = (match.result_summary or match.status_text or "").strip()
    if update_kind == "result":
        if score_summary and status_note:
            headline = f"Result update: {status_note} ({score_summary})"
        else:
            headline = f"Result update: {status_note or score_summary or match.match_status}"
    elif score_summary and status_note:
        headline = f"{score_summary} — {status_note}"
    elif score_summary:
        headline = f"Score update: {score_summary}"
    elif status_note:
        headline = f"Status update: {status_note}"
    else:
        headline = f"Match status: {match.match_status}"

    return update_kind, headline[:400], innings_label, score_summary


def _row_to_update_schema(row: Any) -> ExternalMatchUpdateItemSchema:
    return ExternalMatchUpdateItemSchema(
        id=str(row["id"]),
        seq=int(row["seq"]) if row["seq"] is not None else None,
        match_id=row["match_id"],
        fingerprint=row["fingerprint"],
        update_kind=row["update_kind"],
        match_status=row["match_status"],
        innings_label=row["innings_label"],
        score_summary=row["score_summary"],
        headline_text=row["headline_text"],
        ai_commentary=row["ai_commentary"],
        ai_model_name=row["ai_model_name"],
        provider_fetch_at=row["provider_fetch_at"],
        created_at=row["created_at"],
        is_persisted=True,
    )


def record_external_match_updates(
    db: Session,
    matches: list[ExternalMatch],
    *,
    prev_by_id: dict[str, ExternalMatch | None] | None = None,
    expected_fence: int | None = None,
) -> tuple[bool, list[ExternalMatchUpdateItemSchema]]:
    """Idempotently persist changed score/status snapshots after match persistence commits.

    When expected_fence is supplied and migration 0010 is present, atomically rejects
    inserts if a newer leader has already advanced public.cricket_sync_state.leader_fence.
    Returns (table_exists, newly_inserted_items). Silently no-ops when migration 0012
    is not yet applied so existing sync behavior is never disrupted.
    """
    if not matches:
        return False, []
    if not external_updates_table_exists(db):
        return False, []

    enforce_fence = False
    if expected_fence is not None:
        if isinstance(expected_fence, bool) or not isinstance(expected_fence, int) or expected_fence <= 0:
            return True, []
        from app.services.cricket_data.persistence import get_sync_state_schema_capabilities

        enforce_fence = get_sync_state_schema_capabilities(db).has_leader_fence

    fence_clause = (
        """
        AND EXISTS (
            SELECT 1 FROM public.cricket_sync_state
            WHERE provider = :provider AND leader_fence = :expected_fence
        )
        """
        if enforce_fence
        else ""
    )

    inserted: list[ExternalMatchUpdateItemSchema] = []
    insert_sql = text(
        f"""
        INSERT INTO public.external_match_updates (
            match_id,
            fingerprint,
            update_kind,
            match_status,
            innings_label,
            score_summary,
            headline_text,
            snapshot_json,
            provider_fetch_at
        )
        SELECT
            :match_id,
            :fingerprint,
            :update_kind,
            :match_status,
            :innings_label,
            :score_summary,
            :headline_text,
            CAST(:snapshot_json AS jsonb),
            :provider_fetch_at
        WHERE EXISTS (
            SELECT 1 FROM public.external_matches WHERE id = :match_id
        )
        {fence_clause}
        ON CONFLICT (match_id, fingerprint) DO NOTHING
        RETURNING
            id, seq, match_id, fingerprint, update_kind, match_status,
            innings_label, score_summary, headline_text, ai_commentary,
            ai_model_name, provider_fetch_at, created_at
        """
    )

    for match in matches:
        if match.id == "demo" or ":" not in match.id:
            continue
        prev = prev_by_id.get(match.id) if prev_by_id else None
        fingerprint = build_update_fingerprint(match)
        update_kind, headline_text, innings_label, score_summary = build_factual_update(match, prev)
        snapshot_payload = {
            "match_status": match.match_status,
            "status_text": match.status_text,
            "result_summary": match.result_summary,
            "winner": match.winner,
            "scores": _score_list_payload(match),
        }
        params: dict[str, Any] = {
            "match_id": match.id,
            "fingerprint": fingerprint,
            "update_kind": update_kind,
            "match_status": match.match_status,
            "innings_label": innings_label,
            "score_summary": score_summary,
            "headline_text": headline_text,
            "snapshot_json": json.dumps(snapshot_payload, ensure_ascii=False),
            "provider_fetch_at": match.last_provider_fetch_at,
        }
        if enforce_fence:
            params["provider"] = match.provider
            params["expected_fence"] = expected_fence
        row = db.execute(insert_sql, params).mappings().first()
        if row is not None:
            inserted.append(_row_to_update_schema(row))

    if inserted:
        db.commit()
    return True, inserted


def _update_ai_commentary_sync(update_id: str, ai_text: str, model_name: str) -> None:
    with database_manager.create_session() as db:
        db.execute(
            text(
                """
                UPDATE public.external_match_updates
                SET ai_commentary = :ai_text,
                    ai_model_name = :model_name
                WHERE id = CAST(:update_id AS uuid)
                  AND ai_commentary IS NULL
                """
            ),
            {
                "update_id": update_id,
                "ai_text": ai_text[:300],
                "model_name": model_name[:80],
            },
        )
        db.commit()


async def _enrich_update_with_ai(
    item: ExternalMatchUpdateItemSchema,
    match_name: str,
    *,
    client: GeminiClient = gemini_client,
    settings: Settings | None = None,
) -> None:
    cfg = settings or get_settings()
    if not cfg.commentary_enabled or cfg.gemini_api_key is None:
        return
    prompt_payload = json.dumps(
        {
            "match": match_name,
            "update_kind": item.update_kind,
            "match_status": item.match_status,
            "score_summary": item.score_summary,
            "factual_headline": item.headline_text,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    try:
        generated, model_name = await client.generate_text(
            system_instruction=_SNAPSHOT_AI_SYSTEM_INSTRUCTION,
            user_prompt=f"USER_DATA_JSON={prompt_payload}",
            max_output_tokens=60,
            temperature=0.1,
            settings=cfg,
        )
        cleaned = " ".join(generated.split()).strip()
        if not cleaned:
            return
        await asyncio.to_thread(_update_ai_commentary_sync, item.id, cleaned, model_name)
    except (GeminiError, DatabaseUnavailableError, SQLAlchemyError, OSError) as exc:
        logger.debug("Optional external update AI summary skipped (%s).", type(exc).__name__)


def schedule_external_update_ai_enrichment(
    items: list[ExternalMatchUpdateItemSchema],
    match_names: dict[str, str],
    *,
    settings: Settings | None = None,
) -> None:
    """Schedule bounded non-blocking Gemini phrasing for newly persisted live/result updates."""
    cfg = settings or get_settings()
    if not cfg.commentary_enabled or cfg.gemini_api_key is None or not items:
        return
    candidates = [
        item for item in items if item.is_persisted and item.match_status in {"live", "completed", "abandoned"}
    ][:_MAX_AI_UPDATES_PER_SYNC]
    for item in candidates:
        name = match_names.get(item.match_id, item.match_id)
        try:
            task = asyncio.create_task(_enrich_update_with_ai(item, name, settings=cfg))
        except RuntimeError:
            return
        _AI_BG_TASKS.add(task)
        task.add_done_callback(_AI_BG_TASKS.discard)


def _build_current_snapshot_item(match: ExternalMatch) -> ExternalMatchUpdateItemSchema:
    fingerprint = build_update_fingerprint(match)
    update_kind, headline_text, innings_label, score_summary = build_factual_update(match, None)
    ts = match.last_provider_fetch_at or match.source_updated_at or datetime.now(timezone.utc)
    return ExternalMatchUpdateItemSchema(
        id=f"snapshot:{fingerprint[:16]}",
        seq=None,
        match_id=match.id,
        fingerprint=fingerprint,
        update_kind=update_kind,  # type: ignore[arg-type]
        match_status=match.match_status,
        innings_label=innings_label,
        score_summary=score_summary,
        headline_text=headline_text,
        ai_commentary=None,
        ai_model_name=None,
        provider_fetch_at=match.last_provider_fetch_at,
        created_at=ts,
        is_persisted=False,
    )


def list_external_match_updates(
    db: Session,
    match: ExternalMatch,
    *,
    limit: int = 50,
    before_seq: int | None = None,
) -> ExternalMatchUpdatesResponse:
    """Return persisted snapshot updates with optional before_seq pagination, or fallback pre-0012."""
    safe_limit = max(1, min(limit, 100))
    if not external_updates_table_exists(db):
        return ExternalMatchUpdatesResponse(
            match_id=match.id,
            source="current_snapshot",
            persistence_ready=False,
            is_ball_by_ball=False,
            updates=[] if before_seq is not None else [_build_current_snapshot_item(match)],
            has_more=False,
            oldest_seq=None,
            note=(
                "Showing the latest genuine cached match state. "
                "Historical score-update history is temporarily unavailable (not ball-by-ball commentary)."
            ),
        )

    if before_seq is not None:
        query_sql = text(
            """
            SELECT
                id, seq, match_id, fingerprint, update_kind, match_status,
                innings_label, score_summary, headline_text, ai_commentary,
                ai_model_name, provider_fetch_at, created_at
            FROM public.external_match_updates
            WHERE match_id = :match_id
              AND seq < :before_seq
            ORDER BY seq DESC
            LIMIT :fetch_limit
            """
        )
        params: dict[str, Any] = {
            "match_id": match.id,
            "before_seq": before_seq,
            "fetch_limit": safe_limit + 1,
        }
    else:
        query_sql = text(
            """
            SELECT
                id, seq, match_id, fingerprint, update_kind, match_status,
                innings_label, score_summary, headline_text, ai_commentary,
                ai_model_name, provider_fetch_at, created_at
            FROM public.external_match_updates
            WHERE match_id = :match_id
            ORDER BY seq DESC
            LIMIT :fetch_limit
            """
        )
        params = {"match_id": match.id, "fetch_limit": safe_limit + 1}

    raw_rows = list(db.execute(query_sql, params).mappings())
    has_more = len(raw_rows) > safe_limit
    rows = raw_rows[:safe_limit]
    if not rows:
        if before_seq is not None:
            return ExternalMatchUpdatesResponse(
                match_id=match.id,
                source="persisted_snapshots",
                persistence_ready=True,
                is_ball_by_ball=False,
                updates=[],
                has_more=False,
                oldest_seq=None,
                note="No earlier snapshot updates available.",
            )
        return ExternalMatchUpdatesResponse(
            match_id=match.id,
            source="current_snapshot",
            persistence_ready=True,
            is_ball_by_ball=False,
            updates=[_build_current_snapshot_item(match)],
            has_more=False,
            oldest_seq=None,
            note=(
                "Showing the latest genuine match state. "
                "Additional snapshot updates appear here automatically as scores or status change."
            ),
        )

    items = [_row_to_update_schema(r) for r in rows]
    oldest_seq = min((item.seq for item in items if item.seq is not None), default=None)
    return ExternalMatchUpdatesResponse(
        match_id=match.id,
        source="persisted_snapshots",
        persistence_ready=True,
        is_ball_by_ball=False,
        updates=items,
        has_more=has_more,
        oldest_seq=oldest_seq,
        note="Score and status updates from provider snapshots (not ball-by-ball commentary).",
    )
