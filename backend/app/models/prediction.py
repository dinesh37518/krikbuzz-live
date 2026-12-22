"""SQLAlchemy ORM model for over-based run predictions."""

from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class Prediction(Base):
    """Stores one user's predicted run total for a specific innings over."""

    __tablename__ = "predictions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["innings_id", "match_id"],
            ["innings.id", "innings.match_id"],
            name="fk_predictions_innings_match",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "user_id",
            "innings_id",
            "target_over_number",
            name="uq_predictions_user_innings_over",
        ),
        CheckConstraint("target_over_number >= 0", name="chk_predictions_over_non_negative"),
        CheckConstraint(
            "predicted_runs >= 0 AND predicted_runs <= 60",
            name="chk_predictions_runs_range",
        ),
        CheckConstraint(
            "actual_runs IS NULL OR actual_runs >= 0",
            name="chk_predictions_actual_non_negative",
        ),
        CheckConstraint("points_awarded >= 0", name="chk_predictions_points_non_negative"),
        CheckConstraint(
            "status IN ('pending', 'scored', 'void')",
            name="chk_predictions_status",
        ),
        CheckConstraint(
            "status <> 'scored' OR actual_runs IS NOT NULL",
            name="chk_predictions_scored_actual",
        ),
        Index(
            "idx_predictions_innings_match_over_status",
            "innings_id",
            "match_id",
            "target_over_number",
            "status",
        ),
        Index(
            "idx_predictions_match_status_points",
            "match_id",
            "status",
            "points_awarded",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    match_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("matches.id", ondelete="RESTRICT"),
        nullable=False,
    )
    innings_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    user_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    target_over_number: Mapped[int] = mapped_column(Integer, nullable=False)
    predicted_runs: Mapped[int] = mapped_column(Integer, nullable=False)
    actual_runs: Mapped[int | None] = mapped_column(Integer, nullable=True)
    points_awarded: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="pending")
    scored_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )

    user: Mapped["User"] = relationship("User")  # type: ignore[name-defined]  # noqa: F821
