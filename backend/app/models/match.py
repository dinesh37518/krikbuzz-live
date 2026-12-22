"""Match ORM model."""

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    SmallInteger,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.innings import Innings
    from app.models.team import Team


class Match(Base):
    """Persisted cricket match record (stable text ID supports id='demo')."""

    __tablename__ = "matches"
    __table_args__ = (
        CheckConstraint(
            "match_status IN ('scheduled', 'live', 'completed')",
            name="status_valid",
        ),
        CheckConstraint("current_innings >= 1", name="current_innings_positive"),
        CheckConstraint("overs_limit >= 1 AND overs_limit <= 50", name="overs_limit_range"),
        CheckConstraint("home_team_id <> away_team_id", name="distinct_teams"),
        Index("idx_matches_status_scheduled_at", "match_status", "scheduled_at"),
        Index("idx_matches_home_team_id", "home_team_id"),
        Index("idx_matches_away_team_id", "away_team_id"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    home_team_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("teams.id", ondelete="RESTRICT"), nullable=False
    )
    away_team_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("teams.id", ondelete="RESTRICT"), nullable=False
    )
    competition_name: Mapped[str] = mapped_column(Text, nullable=False)
    venue: Mapped[str] = mapped_column(Text, nullable=False)
    match_status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'scheduled'"), default="scheduled"
    )
    current_innings: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("1"), default=1
    )
    overs_limit: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("20"), default=20
    )
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    home_team: Mapped["Team"] = relationship("Team", foreign_keys=[home_team_id], lazy="joined")
    away_team: Mapped["Team"] = relationship("Team", foreign_keys=[away_team_id], lazy="joined")
    innings: Mapped[list["Innings"]] = relationship(
        "Innings",
        back_populates="match",
        order_by="Innings.innings_number",
    )
