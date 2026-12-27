"""SQLAlchemy ORM model for deduplicated external match snapshot updates.

Drafted alongside migration 0012 (NOT yet applied). In PostgreSQL, match_id enforces
FOREIGN KEY REFERENCES public.external_matches(id) ON DELETE RESTRICT.
"""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Index, JSON, Text, UniqueConstraint, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ExternalMatchUpdate(Base):
    """Persisted factual score/status snapshot updates for external provider matches."""

    __tablename__ = "external_match_updates"
    __table_args__ = (
        UniqueConstraint("seq", name="uq_external_match_updates_seq"),
        UniqueConstraint("match_id", "fingerprint", name="uq_external_match_updates_match_fingerprint"),
        CheckConstraint(
            "update_kind IN ('snapshot', 'innings_change', 'status_change', 'result')",
            name="chk_external_match_updates_kind",
        ),
        CheckConstraint(
            "match_status IN ('live', 'upcoming', 'completed', 'abandoned', 'postponed', 'unknown')",
            name="chk_external_match_updates_status",
        ),
        CheckConstraint(
            "match_id <> 'demo' AND match_id LIKE '_%:%'",
            name="chk_external_match_updates_is_external",
        ),
        Index("idx_external_match_updates_match_seq", "match_id", "seq"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    match_id: Mapped[str] = mapped_column(Text, nullable=False)
    fingerprint: Mapped[str] = mapped_column(Text, nullable=False)
    update_kind: Mapped[str] = mapped_column(Text, nullable=False, default="snapshot")
    match_status: Mapped[str] = mapped_column(Text, nullable=False)
    innings_label: Mapped[str | None] = mapped_column(Text, nullable=True)
    score_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    headline_text: Mapped[str] = mapped_column(Text, nullable=False)
    ai_commentary: Mapped[str | None] = mapped_column(Text, nullable=True)
    ai_model_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    snapshot_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    provider_fetch_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
