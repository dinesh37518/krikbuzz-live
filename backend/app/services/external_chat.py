"""Persistent moderated fan chat for external provider matches.

Strictly isolated from internal/demo public.chat_messages (uses public.external_match_chat_messages
with FK to public.external_matches, drafted in migration 0012 — NOT yet applied), while reusing
ALL shared chat security primitives from app.services.chat:
- moderate_chat_message() (Unicode normalization + deterministic regex + fail-closed Gemini)
- chat_rate_limiter (5 messages / 10s atomic Redis sliding-window Lua limiter, fail-closed)
- dual-stream independent seq/moderation_rev pagination and SQL-masked fan tombstones
- per-match PostgreSQL advisory xact lock in dedicated 'krikbuzz:ext_chat' namespace
"""

from datetime import datetime, timezone
import threading
from typing import Any
from uuid import UUID
import weakref

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db.session import database_manager
from app.models.user import User
from app.schemas.engagement import (
    ChatHistoryResponse,
    ChatMessageResponse,
    ChatRemovalTombstone,
    ModerationQueueResponse,
)
from app.services.chat import (
    ChatMessageNotFoundError,
    _MAX_TOMBSTONES_PER_SYNC,
    _merge_stream_messages,
    _row_to_chat_response,
)
from app.services.matches import MatchNotFoundError


class ExternalChatSchemaMissingError(RuntimeError):
    """Raised when migration 0012 (public.external_match_chat_messages) is not yet applied."""


_EXT_CHAT_SCHEMA_LOCK = threading.Lock()
_EXT_CHAT_SCHEMA_CACHE: weakref.WeakKeyDictionary[Any, bool] = weakref.WeakKeyDictionary()
_EXT_CHAT_TABLE_SQL = text("SELECT to_regclass('public.external_match_chat_messages') IS NOT NULL")


def _invalidate_ext_chat_schema_cache(engine: Any | None = None) -> None:
    with _EXT_CHAT_SCHEMA_LOCK:
        if engine is None:
            _EXT_CHAT_SCHEMA_CACHE.clear()
            return
        try:
            _EXT_CHAT_SCHEMA_CACHE.pop(engine, None)
        except TypeError:
            pass


database_manager.register_dispose_hook(_invalidate_ext_chat_schema_cache)


def external_chat_schema_ready(db: Session) -> bool:
    """Detect migration 0012 external chat table once per engine (positive-only cache)."""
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
        with _EXT_CHAT_SCHEMA_LOCK:
            if _EXT_CHAT_SCHEMA_CACHE.get(engine) is True:
                return True

    exists = bool(db.execute(_EXT_CHAT_TABLE_SQL).scalar())
    if exists and engine is not None:
        with _EXT_CHAT_SCHEMA_LOCK:
            _EXT_CHAT_SCHEMA_CACHE[engine] = True
    return exists


def _require_external_chat_schema(db: Session) -> None:
    if not external_chat_schema_ready(db):
        raise ExternalChatSchemaMissingError(
            "External match chat is temporarily unavailable until database migration 0012 is applied."
        )


def _acquire_external_match_chat_lock(db: Session, match_id: str) -> None:
    """Serialize per-match seq and moderation_rev allocation in isolated namespace."""
    dialect_name = getattr(getattr(db.get_bind(), "dialect", None), "name", None)
    if dialect_name != "postgresql":
        return
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext('krikbuzz:ext_chat'), hashtext(:match_id))"),
        {"match_id": match_id},
    )


def ensure_external_chat_match_exists(db: Session, match_id: str) -> None:
    """Verify match_id is a valid persisted external match before rate-limiting or AI moderation."""
    if not match_id or match_id == "demo" or ":" not in match_id:
        raise MatchNotFoundError(f"External match '{match_id}' was not found.")
    exists = db.execute(
        text("SELECT id FROM public.external_matches WHERE id = :match_id"),
        {"match_id": match_id},
    ).scalar()
    if exists is None:
        raise MatchNotFoundError(f"External match '{match_id}' was not found.")


def ensure_external_chat_ready(db: Session, match_id: str) -> None:
    """Validate external match existence and migration 0012 schema readiness."""
    ensure_external_chat_match_exists(db, match_id)
    _require_external_chat_schema(db)


def list_external_chat_messages(
    db: Session,
    match_id: str,
    *,
    limit: int = 50,
    include_moderated: bool = False,
    after_seq: int | None = None,
    before_seq: int | None = None,
    after_mod_rev: int | None = None,
) -> ChatHistoryResponse:
    """List external match chat with independent seq and moderation_rev cursor pagination."""
    if after_seq is not None and before_seq is not None:
        raise ValueError("Provide either after_seq or before_seq, not both.")

    ensure_external_chat_ready(db, match_id)

    safe_limit = max(1, min(limit, 200))
    mod_limit = min(safe_limit, _MAX_TOMBSTONES_PER_SYNC)
    status_clause = "" if include_moderated else "AND cm.moderation_status = 'approved'"

    if after_seq is not None:
        new_raw_rows = list(
            db.execute(
                text(
                    f"""
                    SELECT
                        cm.id, cm.match_id, cm.user_id, u.name AS user_name, u.role AS user_role,
                        cm.body, cm.moderation_status, cm.moderation_reason,
                        cm.reviewed_by, cm.reviewed_at, cm.created_at,
                        cm.seq, cm.moderation_rev
                    FROM public.external_match_chat_messages cm
                    JOIN public.users u ON u.id = cm.user_id
                    WHERE cm.match_id = :match_id
                      AND cm.seq > :after_seq
                      {status_clause}
                    ORDER BY cm.seq ASC
                    LIMIT :fetch_limit
                    """
                ),
                {
                    "match_id": match_id,
                    "after_seq": after_seq,
                    "fetch_limit": safe_limit + 1,
                },
            ).mappings()
        )
        has_more_messages = len(new_raw_rows) > safe_limit
        new_page_rows = new_raw_rows[:safe_limit]
        new_messages = [_row_to_chat_response(r) for r in new_page_rows]
        latest_seq = (
            int(new_page_rows[-1]["seq"])
            if new_page_rows and new_page_rows[-1]["seq"] is not None
            else after_seq
        )

        mod_messages: list[ChatMessageResponse] = []
        removed_tombstones: list[ChatRemovalTombstone] = []
        removed_ids: list[UUID] = []
        has_more_mod_changes = False
        if after_mod_rev is not None:
            if include_moderated:
                mod_sql = text(
                    """
                    SELECT
                        cm.id, cm.match_id, cm.user_id, u.name AS user_name, u.role AS user_role,
                        cm.body, cm.moderation_status, cm.moderation_reason,
                        cm.reviewed_by, cm.reviewed_at, cm.created_at,
                        cm.seq, cm.moderation_rev
                    FROM public.external_match_chat_messages cm
                    JOIN public.users u ON u.id = cm.user_id
                    WHERE cm.match_id = :match_id
                      AND cm.moderation_rev > :after_mod_rev
                    ORDER BY cm.moderation_rev ASC
                    LIMIT :mod_fetch_limit
                    """
                )
            else:
                mod_sql = text(
                    """
                    SELECT
                        cm.id,
                        cm.match_id,
                        cm.seq,
                        cm.moderation_rev,
                        cm.moderation_status,
                        CASE WHEN cm.moderation_status = 'approved' THEN cm.user_id ELSE NULL END AS user_id,
                        CASE WHEN cm.moderation_status = 'approved' THEN u.name ELSE NULL END AS user_name,
                        CASE WHEN cm.moderation_status = 'approved' THEN u.role ELSE NULL END AS user_role,
                        CASE WHEN cm.moderation_status = 'approved' THEN cm.body ELSE NULL END AS body,
                        CASE WHEN cm.moderation_status = 'approved' THEN cm.moderation_reason ELSE NULL END AS moderation_reason,
                        CASE WHEN cm.moderation_status = 'approved' THEN cm.reviewed_by ELSE NULL END AS reviewed_by,
                        CASE WHEN cm.moderation_status = 'approved' THEN cm.reviewed_at ELSE NULL END AS reviewed_at,
                        CASE WHEN cm.moderation_status = 'approved' THEN cm.created_at ELSE NULL END AS created_at
                    FROM public.external_match_chat_messages cm
                    JOIN public.users u ON u.id = cm.user_id
                    WHERE cm.match_id = :match_id
                      AND cm.moderation_rev > :after_mod_rev
                    ORDER BY cm.moderation_rev ASC
                    LIMIT :mod_fetch_limit
                    """
                )
            mod_raw_rows = list(
                db.execute(
                    mod_sql,
                    {
                        "match_id": match_id,
                        "after_mod_rev": after_mod_rev,
                        "mod_fetch_limit": mod_limit + 1,
                    },
                ).mappings()
            )
            has_more_mod_changes = len(mod_raw_rows) > mod_limit
            mod_page_rows = mod_raw_rows[:mod_limit]
            for row in mod_page_rows:
                row_rev = int(row["moderation_rev"]) if row["moderation_rev"] is not None else 0
                if include_moderated or row["moderation_status"] == "approved":
                    mod_messages.append(_row_to_chat_response(row))
                else:
                    tombstone = ChatRemovalTombstone(id=row["id"], moderation_rev=row_rev)
                    removed_tombstones.append(tombstone)
                    removed_ids.append(tombstone.id)
            latest_mod_rev = (
                int(mod_page_rows[-1]["moderation_rev"])
                if mod_page_rows and mod_page_rows[-1]["moderation_rev"] is not None
                else after_mod_rev
            )
        else:
            meta_mod = db.execute(
                text(
                    """
                    SELECT COALESCE(MAX(moderation_rev), 0) AS max_mod_rev
                    FROM public.external_match_chat_messages
                    WHERE match_id = :match_id
                    """
                ),
                {"match_id": match_id},
            ).scalar()
            latest_mod_rev = int(meta_mod or 0)

        messages = _merge_stream_messages(new_messages, mod_messages)
        if not include_moderated and removed_tombstones:
            tombstone_rev_by_id = {t.id: t.moderation_rev for t in removed_tombstones}
            messages = [
                m
                for m in messages
                if not (
                    m.id in tombstone_rev_by_id
                    and tombstone_rev_by_id[m.id] >= (m.moderation_rev or 0)
                )
            ]
        oldest_seq = messages[0].seq if messages else None
        return ChatHistoryResponse(
            match_id=match_id,
            messages=messages,
            has_more=has_more_messages or has_more_mod_changes,
            has_more_messages=has_more_messages,
            has_more_mod_changes=has_more_mod_changes,
            oldest_seq=oldest_seq,
            latest_seq=latest_seq,
            latest_mod_rev=latest_mod_rev,
            removed_message_ids=removed_ids,
            removed_tombstones=removed_tombstones,
            cursor_supported=True,
        )

    if before_seq is not None:
        meta_row = db.execute(
            text(
                """
                SELECT
                    COALESCE(MAX(seq), 0) AS max_seq,
                    COALESCE(MAX(moderation_rev), 0) AS max_mod_rev
                FROM public.external_match_chat_messages
                WHERE match_id = :match_id
                """
            ),
            {"match_id": match_id},
        ).mappings().first()
        raw_rows = list(
            db.execute(
                text(
                    f"""
                    SELECT
                        cm.id, cm.match_id, cm.user_id, u.name AS user_name, u.role AS user_role,
                        cm.body, cm.moderation_status, cm.moderation_reason,
                        cm.reviewed_by, cm.reviewed_at, cm.created_at,
                        cm.seq, cm.moderation_rev
                    FROM public.external_match_chat_messages cm
                    JOIN public.users u ON u.id = cm.user_id
                    WHERE cm.match_id = :match_id
                      AND cm.seq < :before_seq
                      {status_clause}
                    ORDER BY cm.seq DESC
                    LIMIT :fetch_limit
                    """
                ),
                {
                    "match_id": match_id,
                    "before_seq": before_seq,
                    "fetch_limit": safe_limit + 1,
                },
            ).mappings()
        )
        has_more_older = len(raw_rows) > safe_limit
        page_rows = list(reversed(raw_rows[:safe_limit]))
        messages = [_row_to_chat_response(r) for r in page_rows]
        oldest_seq = messages[0].seq if messages else None
        return ChatHistoryResponse(
            match_id=match_id,
            messages=messages,
            has_more=has_more_older,
            has_more_messages=has_more_older,
            has_more_mod_changes=False,
            oldest_seq=oldest_seq,
            latest_seq=int(meta_row["max_seq"]) if meta_row is not None else 0,
            latest_mod_rev=int(meta_row["max_mod_rev"]) if meta_row is not None else 0,
            removed_message_ids=[],
            removed_tombstones=[],
            cursor_supported=True,
        )

    meta_row = db.execute(
        text(
            """
            SELECT
                COALESCE(MAX(seq), 0) AS max_seq,
                COALESCE(MAX(moderation_rev), 0) AS max_mod_rev
            FROM public.external_match_chat_messages
            WHERE match_id = :match_id
            """
        ),
        {"match_id": match_id},
    ).mappings().first()
    raw_rows = list(
        db.execute(
            text(
                f"""
                SELECT
                    cm.id, cm.match_id, cm.user_id, u.name AS user_name, u.role AS user_role,
                    cm.body, cm.moderation_status, cm.moderation_reason,
                    cm.reviewed_by, cm.reviewed_at, cm.created_at,
                    cm.seq, cm.moderation_rev
                FROM public.external_match_chat_messages cm
                JOIN public.users u ON u.id = cm.user_id
                WHERE cm.match_id = :match_id
                  {status_clause}
                ORDER BY cm.seq DESC
                LIMIT :fetch_limit
                """
            ),
            {"match_id": match_id, "fetch_limit": safe_limit + 1},
        ).mappings()
    )
    has_more_older = len(raw_rows) > safe_limit
    page_rows = list(reversed(raw_rows[:safe_limit]))
    messages = [_row_to_chat_response(r) for r in page_rows]
    oldest_seq = messages[0].seq if messages else None
    match_max_seq = int(meta_row["max_seq"]) if meta_row is not None else 0
    match_max_mod_rev = int(meta_row["max_mod_rev"]) if meta_row is not None else 0
    page_max_seq = max((m.seq for m in messages if isinstance(m.seq, int)), default=0)
    page_max_mod_rev = max(
        (m.moderation_rev for m in messages if isinstance(m.moderation_rev, int)),
        default=0,
    )
    return ChatHistoryResponse(
        match_id=match_id,
        messages=messages,
        has_more=has_more_older,
        has_more_messages=has_more_older,
        has_more_mod_changes=False,
        oldest_seq=oldest_seq,
        latest_seq=max(match_max_seq, page_max_seq),
        latest_mod_rev=max(match_max_mod_rev, page_max_mod_rev),
        removed_message_ids=[],
        removed_tombstones=[],
        cursor_supported=True,
    )


def persist_external_chat_message(
    db: Session,
    *,
    match_id: str,
    user: User,
    body: str,
    moderation_status: str,
    moderation_reason: str | None,
) -> ChatMessageResponse:
    """Persist a moderated external match chat message strictly serialized per match."""
    ensure_external_chat_ready(db, match_id)
    _acquire_external_match_chat_lock(db, match_id)
    author_name = user.name
    author_role = user.role

    row = db.execute(
        text(
            """
            INSERT INTO public.external_match_chat_messages (
                match_id, user_id, body, moderation_status, moderation_reason
            )
            VALUES (
                :match_id, :user_id, :body, :moderation_status, :moderation_reason
            )
            RETURNING
                id, match_id, user_id, body, moderation_status, moderation_reason,
                reviewed_by, reviewed_at, created_at, seq, moderation_rev
            """
        ),
        {
            "match_id": match_id,
            "user_id": user.id,
            "body": body,
            "moderation_status": moderation_status,
            "moderation_reason": moderation_reason,
        },
    ).mappings().one()
    db.commit()
    return ChatMessageResponse(
        id=row["id"],
        match_id=row["match_id"],
        user_id=row["user_id"],
        user_name=author_name,
        user_role=author_role,  # type: ignore[arg-type]
        body=row["body"],
        moderation_status=row["moderation_status"],
        moderation_reason=row["moderation_reason"],
        reviewed_by=row["reviewed_by"],
        reviewed_at=row["reviewed_at"],
        created_at=row["created_at"],
        seq=int(row["seq"]) if row["seq"] is not None else None,
        moderation_rev=int(row["moderation_rev"]) if row["moderation_rev"] is not None else None,
    )


def update_external_chat_moderation(
    db: Session,
    *,
    match_id: str,
    message_id: UUID,
    reviewer_id: UUID,
    moderation_status: str,
    moderation_reason: str | None,
) -> ChatMessageResponse:
    """Admin-audited moderation update with monotonic moderation_rev per match."""
    _require_external_chat_schema(db)
    _acquire_external_match_chat_lock(db, match_id)

    row = db.execute(
        text(
            """
            UPDATE public.external_match_chat_messages cm
            SET moderation_status = :moderation_status,
                moderation_reason = :moderation_reason,
                reviewed_by = :reviewer_id,
                reviewed_at = :reviewed_at,
                moderation_rev = nextval('public.external_chat_messages_mod_rev_seq')
            FROM public.users u
            WHERE cm.id = :message_id
              AND cm.match_id = :match_id
              AND u.id = cm.user_id
            RETURNING
                cm.id, cm.match_id, cm.user_id, u.name AS user_name, u.role AS user_role,
                cm.body, cm.moderation_status, cm.moderation_reason,
                cm.reviewed_by, cm.reviewed_at, cm.created_at,
                cm.seq, cm.moderation_rev
            """
        ),
        {
            "message_id": message_id,
            "match_id": match_id,
            "reviewer_id": reviewer_id,
            "reviewed_at": datetime.now(timezone.utc),
            "moderation_status": moderation_status,
            "moderation_reason": moderation_reason.strip() if moderation_reason else None,
        },
    ).mappings().first()
    if row is None:
        raise ChatMessageNotFoundError("External chat message not found.")
    db.commit()
    return _row_to_chat_response(row)


def list_external_moderation_queue(
    db: Session,
    *,
    status_filter: str = "all",
    page: int = 1,
    page_size: int = 25,
    match_id: str | None = None,
) -> ModerationQueueResponse:
    """Snapshot-consistent paginated admin moderation queue for external match chat."""
    _require_external_chat_schema(db)
    safe_page = max(1, int(page))
    safe_size = max(1, min(int(page_size), 100))
    offset = (safe_page - 1) * safe_size

    where_parts: list[str] = []
    params: dict[str, Any] = {"limit": safe_size, "offset": offset}
    if status_filter == "all":
        where_parts.append("cm.moderation_status IN ('pending_review', 'flagged', 'rejected', 'removed')")
    else:
        where_parts.append("cm.moderation_status = :status_filter")
        params["status_filter"] = status_filter
    if match_id:
        where_parts.append("cm.match_id = :match_id")
        params["match_id"] = match_id
    where_sql = " AND ".join(where_parts)

    pending_sql = "cm2.moderation_status = 'pending_review'"
    if match_id:
        pending_sql += " AND cm2.match_id = :match_id"

    rows = list(
        db.execute(
            text(
                f"""
                SELECT
                    cm.id, cm.match_id, cm.user_id, u.name AS user_name, u.role AS user_role,
                    cm.body, cm.moderation_status, cm.moderation_reason,
                    cm.reviewed_by, cm.reviewed_at, cm.created_at,
                    cm.seq, cm.moderation_rev,
                    COUNT(*) OVER () AS _filtered_total,
                    (SELECT COUNT(*) FROM public.external_match_chat_messages cm2 WHERE {pending_sql}) AS _pending_total
                FROM public.external_match_chat_messages cm
                JOIN public.users u ON u.id = cm.user_id
                WHERE {where_sql}
                ORDER BY
                    CASE cm.moderation_status
                        WHEN 'pending_review' THEN 0
                        WHEN 'flagged' THEN 1
                        WHEN 'rejected' THEN 2
                        WHEN 'removed' THEN 3
                        ELSE 4
                    END ASC,
                    CASE WHEN cm.moderation_status = 'pending_review' THEN cm.created_at ELSE NULL END ASC NULLS LAST,
                    cm.created_at DESC,
                    cm.id ASC
                OFFSET :offset
                LIMIT :limit
                """
            ),
            params,
        ).mappings()
    )

    if rows:
        total = int(rows[0]["_filtered_total"] or 0)
        pending_count = int(rows[0]["_pending_total"] or 0)
        items = [_row_to_chat_response(r) for r in rows]
    else:
        items = []
        count_params = {k: v for k, v in params.items() if k not in {"limit", "offset"}}
        counts = db.execute(
            text(
                f"""
                SELECT
                    (SELECT COUNT(*) FROM public.external_match_chat_messages cm WHERE {where_sql}) AS filtered_total,
                    (SELECT COUNT(*) FROM public.external_match_chat_messages cm2 WHERE {pending_sql}) AS pending_total
                """
            ),
            count_params,
        ).mappings().first()
        total = int(counts["filtered_total"] or 0) if counts is not None else 0
        pending_count = int(counts["pending_total"] or 0) if counts is not None else 0

    return ModerationQueueResponse(
        items=items,
        total=total,
        pending_review_count=pending_count,
        page=safe_page,
        page_size=safe_size,
        has_more=(offset + len(items)) < total,
        status_filter=status_filter,  # type: ignore[arg-type]
    )
