"""Innings ORM model."""

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.ball import Ball
    from app.models.match import Match
    from app.models.team import Team


class Innings(Base):
    """Persisted match innings summary linked to matches and teams."""

    __tablename__ = "innings"
    __table_args__ = (
        CheckConstraint("innings_number >= 1", name="number_positive"),
        CheckConstraint("batting_team_id <> bowling_team_id", name="distinct_teams"),
        CheckConstraint("total_runs >= 0", name="total_runs_non_negative"),
        CheckConstraint("wickets >= 0 AND wickets <= 10", name="wickets_range"),
        CheckConstraint("legal_balls >= 0", name="legal_balls_non_negative"),
        CheckConstraint("extras >= 0", name="extras_non_negative"),
        CheckConstraint("next_batter_index >= 0", name="next_batter_index_non_negative"),
        CheckConstraint("target_runs IS NULL OR target_runs >= 1", name="target_runs_positive"),
        UniqueConstraint("match_id", "innings_number", name="uq_innings_match_number"),
        UniqueConstraint("id", "match_id", name="uq_innings_id_match"),
        Index("idx_innings_batting_team_id", "batting_team_id"),
        Index("idx_innings_bowling_team_id", "bowling_team_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    match_id: Mapped[str] = mapped_column(
        Text, ForeignKey("matches.id", ondelete="RESTRICT"), nullable=False
    )
    innings_number: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    batting_team_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("teams.id", ondelete="RESTRICT"), nullable=False
    )
    bowling_team_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("teams.id", ondelete="RESTRICT"), nullable=False
    )
    total_runs: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0"), default=0
    )
    wickets: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("0"), default=0
    )
    legal_balls: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0"), default=0
    )
    extras: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0"), default=0
    )
    is_completed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false"), default=False
    )
    striker_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    non_striker_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    bowler_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    next_batter_index: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("2"), default=2
    )
    target_runs: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    match: Mapped["Match"] = relationship("Match", back_populates="innings")
    batting_team: Mapped["Team"] = relationship("Team", foreign_keys=[batting_team_id], lazy="joined")
    bowling_team: Mapped["Team"] = relationship("Team", foreign_keys=[bowling_team_id], lazy="joined")
    balls: Mapped[list["Ball"]] = relationship(
        "Ball",
        back_populates="innings",
        order_by="Ball.sequence_number",
    )
