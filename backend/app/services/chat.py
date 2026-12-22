"""Fan chat persistence, deterministic + optional Gemini moderation, and rate limiting."""

import logging
import re
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.core.config import Settings, get_settings
from app.models.chat import ChatMessage
from app.models.match import Match
from app.models.user import User
from app.schemas.engagement import ChatHistoryResponse, ChatMessageResponse
from app.services.ai_match import AskRateLimiter
from app.services.gemini import GeminiClient, GeminiError, gemini_client
from app.services.matches import MatchNotFoundError

logger = logging.getLogger(__name__)

_BLOCKED_TERMS_PATTERN = re.compile(
    r"\b(fuck|shit|bitch|asshole|bastard|dick|cunt|slur|idiot|stupid\s+idiot|"
    r"kill\s+yourself|kys|spammer|scam\s+link|free\s+crypto|bet\s+now)\b",
    re.IGNORECASE,
)
_SUSPICIOUS_URL_PATTERN = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_EXCESSIVE_REPEAT_PATTERN = re.compile(r"(.)\1{9,}")

_MODERATION_SYSTEM_INSTRUCTION = (
    "You are a cricket fan chat moderator. Classify the message strictly as either "
    "'SAFE' or 'UNSAFE: <short reason>' (under 8 words). Block harassment, hate speech, "
    "slurs, threats, scams, spam links, or explicit sexual/violent content. "
    "Allow passionate cricket banter, cheers, predictions, and emojis."
)


class ChatMessageNotFoundError(LookupError):
    """Raised when a chat message does not exist on the requested match."""


def to_chat_message_response(msg: ChatMessage, user: User) -> ChatMessageResponse:
    """Serialize a ChatMessage joined with its author safely (no email/credentials)."""
    return ChatMessageResponse(
        id=msg.id,
        match_id=msg.match_id,
        user_id=msg.user_id,
        user_name=user.name,
        user_role=user.role,  # type: ignore[arg-type]
        body=msg.body,
        moderation_status=msg.moderation_status,  # type: ignore[arg-type]
        moderation_reason=msg.moderation_reason,
        created_at=msg.created_at,
    )


def run_deterministic_moderation(text: str) -> tuple[str, str | None]:
    """Fast local moderation rules before optional Gemini verification."""
    if _BLOCKED_TERMS_PATTERN.search(text):
        return "removed", "Blocked abusive or spam language."
    if _SUSPICIOUS_URL_PATTERN.search(text):
        return "removed", "External links are not permitted in live fan chat."
    if _EXCESSIVE_REPEAT_PATTERN.search(text):
        return "removed", "Blocked repetitive spam message."
    return "approved", None


async def moderate_chat_message(
    text: str,
    *,
    client: GeminiClient = gemini_client,
    settings: Settings | None = None,
) -> tuple[str, str | None]:
    """Moderate a fan chat message via deterministic rules plus optional Gemini AI."""
    status_val, reason = run_deterministic_moderation(text)
    if status_val != "approved":
        return status_val, reason

    cfg = settings or get_settings()
    if cfg.gemini_api_key is None:
        return "approved", None

    try:
        verdict, _model = await client.generate_text(
            system_instruction=_MODERATION_SYSTEM_INSTRUCTION,
            user_prompt=f"MESSAGE={text}",
            max_output_tokens=30,
            temperature=0.0,
            settings=cfg,
        )
        normalized = verdict.strip()
        if normalized.upper().startswith("UNSAFE"):
            parts = normalized.split(":", 1)
            ai_reason = parts[1].strip()[:120] if len(parts) > 1 and parts[1].strip() else "Flagged by AI moderation."
            return "removed", ai_reason
        return "approved", None
    except GeminiError as exc:
        logger.warning(
            "AI chat moderation unavailable (%s); using deterministic rules only.",
            exc.category,
        )
        return "approved", None


def list_chat_messages(
    db: Session,
    match_id: str,
    *,
    limit: int = 50,
    include_moderated: bool = False,
) -> ChatHistoryResponse:
    """Return recent match chat messages ordered chronologically (oldest to newest)."""
    exists = db.scalar(select(Match.id).where(Match.id == match_id))
    if exists is None:
        raise MatchNotFoundError(f"Match '{match_id}' was not found.")

    stmt = (
        select(ChatMessage)
        .options(joinedload(ChatMessage.user))
        .where(ChatMessage.match_id == match_id)
    )
    if not include_moderated:
        stmt = stmt.where(ChatMessage.moderation_status == "approved")

    rows = list(
        db.scalars(
            stmt.order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc()).limit(limit)
        ).all()
    )
    rows.reverse()

    return ChatHistoryResponse(
        match_id=match_id,
        messages=[to_chat_message_response(msg, msg.user) for msg in rows],
    )


def persist_chat_message(
    db: Session,
    *,
    match_id: str,
    user: User,
    body: str,
    moderation_status: str,
    moderation_reason: str | None,
) -> ChatMessageResponse:
    """Persist a moderated fan chat message in PostgreSQL before any broadcast."""
    exists = db.scalar(select(Match.id).where(Match.id == match_id))
    if exists is None:
        raise MatchNotFoundError(f"Match '{match_id}' was not found.")

    msg = ChatMessage(
        match_id=match_id,
        user_id=user.id,
        body=body,
        moderation_status=moderation_status,
        moderation_reason=moderation_reason,
    )
    db.add(msg)
    db.commit()
    db.refresh(msg)
    return to_chat_message_response(msg, user)


def update_chat_moderation(
    db: Session,
    *,
    match_id: str,
    message_id: UUID,
    moderation_status: str,
    moderation_reason: str | None,
) -> ChatMessageResponse:
    """Admin update for a chat message's moderation state."""
    msg = (
        db.scalars(
            select(ChatMessage)
            .options(joinedload(ChatMessage.user))
            .where(ChatMessage.id == message_id, ChatMessage.match_id == match_id)
        )
        .unique()
        .first()
    )
    if msg is None:
        raise ChatMessageNotFoundError("Chat message not found.")

    msg.moderation_status = moderation_status
    msg.moderation_reason = moderation_reason.strip() if moderation_reason else None
    db.commit()
    db.refresh(msg)
    return to_chat_message_response(msg, msg.user)


chat_rate_limiter = AskRateLimiter()
