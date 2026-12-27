"""Persisted innings-end AI summary with exactly three evidence-supported highlights (G2)."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    JSON,
    SmallInteger,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class InningsSummary(Base):
    """Stores an idempotent, versioned innings summary backed by persisted deliveries."""

    __tablename__ = "innings_summaries"
    __table_args__ = (
        UniqueConstraint(
            "innings_id",
            "source_sequence_boundary",
            name="uq_innings_summaries_innings_boundary",
        ),
        CheckConstraint("innings_number >= 1", name="innings_number_positive"),
        CheckConstraint("source_sequence_boundary >= 0", name="boundary_non_negative"),
        CheckConstraint(
            "status IN ('completed', 'insufficient_data', 'failed')",
            name="status_valid",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    match_id: Mapped[str] = mapped_column(
        Text, ForeignKey("matches.id", ondelete="RESTRICT"), nullable=False
    )
    innings_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("innings.id", ondelete="RESTRICT"), nullable=False
    )
    innings_number: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    source_sequence_boundary: Mapped[int] = mapped_column(BigInteger, nullable=False)
    final_score: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    final_wickets: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    final_overs: Mapped[str] = mapped_column(Text, nullable=False, default="0.0")
    overview_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    highlights_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"),
        nullable=False,
        default=list,
    )
    status: Mapped[str] = mapped_column(Text, nullable=False, default="insufficient_data")
    model_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_category: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
