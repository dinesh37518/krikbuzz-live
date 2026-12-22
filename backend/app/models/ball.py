"""Ball-by-ball delivery ledger ORM model."""

from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    SmallInteger,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.innings import Innings


class Ball(Base):
    """Persisted single delivery event forming the authoritative scorecard ledger."""

    __tablename__ = "balls"
    __table_args__ = (
        ForeignKeyConstraint(
            ["innings_id", "match_id"],
            ["innings.id", "innings.match_id"],
            name="fk_balls_innings_match",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("match_id", "sequence_number", name="uq_balls_match_sequence"),
        UniqueConstraint("innings_id", "over_number", "ball_in_over", name="uq_balls_innings_position"),
        Index("idx_balls_innings_id_match_id", "innings_id", "match_id"),
        CheckConstraint("sequence_number >= 1", name="sequence_positive"),
        CheckConstraint("over_number >= 0", name="over_non_negative"),
        CheckConstraint("ball_in_over >= 1", name="ball_in_over_positive"),
        CheckConstraint("batsman_runs >= 0", name="batsman_runs_non_negative"),
        CheckConstraint("extras >= 0", name="extras_non_negative"),
        CheckConstraint("total_runs >= 0", name="total_runs_non_negative"),
        CheckConstraint("total_runs = batsman_runs + extras", name="total_runs_sum"),
        CheckConstraint(
            "extra_type IS NULL OR extra_type IN ('wide', 'no_ball', 'bye', 'leg_bye', 'penalty')",
            name="extra_type_valid",
        ),
        CheckConstraint(
            "extra_type IS NULL OR extra_type NOT IN ('wide', 'no_ball') OR is_legal_delivery = false",
            name="illegal_extras",
        ),
        CheckConstraint("wicket_type IS NULL OR is_wicket = true", name="wicket_type_requires_wicket"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    match_id: Mapped[str] = mapped_column(
        Text, ForeignKey("matches.id", ondelete="RESTRICT"), nullable=False
    )
    innings_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    sequence_number: Mapped[int] = mapped_column(BigInteger, nullable=False)
    over_number: Mapped[int] = mapped_column(Integer, nullable=False)
    ball_in_over: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    batsman_runs: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("0"), default=0
    )
    extras: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("0"), default=0
    )
    total_runs: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("0"), default=0
    )
    extra_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_wicket: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false"), default=False
    )
    wicket_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_legal_delivery: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true"), default=True
    )
    striker_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    non_striker_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    bowler_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_simulated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false"), default=False
    )
    dismissal_details: Mapped[dict[str, Any] | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    innings: Mapped["Innings"] = relationship(
        "Innings",
        back_populates="balls",
        foreign_keys=[innings_id],
        primaryjoin="Ball.innings_id == Innings.id",
    )
