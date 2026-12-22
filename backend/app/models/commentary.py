"""Persisted AI-generated one-line commentary ORM model."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    SmallInteger,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class BallCommentary(Base):
    """Stores idempotent per-ball commentary and generation status."""

    __tablename__ = "ball_commentary"
    __table_args__ = (
        UniqueConstraint("match_id", "sequence_number", name="uq_ball_commentary_match_sequence"),
        UniqueConstraint("ball_id", name="uq_ball_commentary_ball_id"),
        CheckConstraint("sequence_number >= 1", name="sequence_positive"),
        CheckConstraint("status IN ('pending', 'completed', 'failed')", name="status_valid"),
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        CheckConstraint("status <> 'completed' OR commentary IS NOT NULL", name="completed_text"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    match_id: Mapped[str] = mapped_column(
        Text, ForeignKey("matches.id", ondelete="RESTRICT"), nullable=False
    )
    ball_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("balls.id", ondelete="RESTRICT"), nullable=False
    )
    sequence_number: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'pending'"), default="pending"
    )
    commentary: Mapped[str | None] = mapped_column(Text, nullable=True)
    model_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("0"), default=0
    )
    error_category: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
