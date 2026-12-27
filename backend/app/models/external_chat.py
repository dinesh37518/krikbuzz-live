"""SQLAlchemy ORM model for moderated fan chat messages on external provider matches.

Drafted alongside migration 0012 (NOT yet applied). In PostgreSQL, match_id enforces
FOREIGN KEY REFERENCES public.external_matches(id) ON DELETE RESTRICT so external chat
remains strictly isolated from public.matches and public.chat_messages.
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, Text, UniqueConstraint, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class ExternalMatchChatMessage(Base):
    """Stores moderated fan chat messages for external provider matches."""

    __tablename__ = "external_match_chat_messages"
    __table_args__ = (
        UniqueConstraint("seq", name="uq_external_chat_messages_seq"),
        CheckConstraint(
            "moderation_status IN ('approved', 'pending_review', 'flagged', 'rejected', 'removed')",
            name="chk_external_chat_messages_moderation_status",
        ),
        CheckConstraint(
            "match_id <> 'demo' AND match_id LIKE '_%:%'",
            name="chk_external_chat_messages_is_external",
        ),
        Index("idx_ext_chat_match_created", "match_id", "created_at", "id"),
        Index("idx_ext_chat_user_id", "user_id"),
        Index("idx_ext_chat_moderation_created", "moderation_status", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    match_id: Mapped[str] = mapped_column(Text, nullable=False)
    user_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    body: Mapped[str] = mapped_column(Text, nullable=False)
    moderation_status: Mapped[str] = mapped_column(Text, nullable=False, default="approved")
    moderation_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_by: Mapped[UUID | None] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    moderation_rev: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        onupdate=func.now(),
        server_default=func.now(),
    )

    user: Mapped["User"] = relationship("User", foreign_keys=[user_id])  # type: ignore[name-defined]  # noqa: F821
    reviewer: Mapped["User | None"] = relationship("User", foreign_keys=[reviewed_by])  # type: ignore[name-defined]  # noqa: F821
