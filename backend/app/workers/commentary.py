"""Asynchronous, bounded, idempotent AI commentary pipeline.

Runs strictly AFTER a ball is committed to PostgreSQL and broadcast via WebSockets.
Slow or failing Gemini requests never block the simulator or live ball feed.
"""

import asyncio
from dataclasses import dataclass
import logging
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import joinedload

from app.core.config import Settings, get_settings
from app.db.session import DatabaseManager, DatabaseUnavailableError, database_manager
from app.models.ball import Ball
from app.models.commentary import BallCommentary
from app.models.innings import Innings
from app.models.match import Match
from app.services.ai_match import (
    DeliveryCommentaryContext,
    build_commentary_prompts,
    sanitize_one_line_commentary,
)
from app.services.gemini import (
    GeminiClient,
    GeminiError,
    GeminiUnavailableError,
    gemini_client,
)
from app.services.scorecard import calculate_scorecard
from app.websocket.hub import LiveEventHub, live_event_hub

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CommentaryJob:
    """Identifies one committed persisted ball awaiting commentary generation."""

    match_id: str
    ball_id: UUID
    sequence_number: int


def build_commentary_event(
    *,
    match_id: str,
    sequence_number: int,
    commentary: str,
    model_name: str | None = None,
) -> dict[str, object]:
    """Build the WebSocket commentary event payload with deterministic event_id."""
    event: dict[str, object] = {
        "type": "commentary",
        "event_id": f"commentary:{match_id}:{sequence_number}",
        "match_id": match_id,
        "seq": sequence_number,
        "commentary": commentary,
    }
    if model_name:
        event["model_name"] = model_name
    return event


def build_commentary_status_event(
    *,
    match_id: str,
    sequence_number: int,
    status: str,
    error_category: str | None = None,
) -> dict[str, object]:
    """Build a deterministic status update so clients leave 'pending' on failure."""
    event: dict[str, object] = {
        "type": "commentary_status",
        "event_id": f"commentary_status:{match_id}:{sequence_number}:{status}",
        "match_id": match_id,
        "seq": sequence_number,
        "status": status,
    }
    if error_category:
        event["error_category"] = error_category
    return event


def _load_pending_jobs(db_mgr: DatabaseManager, *, limit: int = 25) -> list[CommentaryJob]:
    """Find persisted deliveries missing completed commentary (never re-runs failed/completed)."""
    with db_mgr.create_session() as db:
        rows = db.execute(
            select(Ball.match_id, Ball.id, Ball.sequence_number)
            .outerjoin(
                BallCommentary,
                (BallCommentary.match_id == Ball.match_id)
                & (BallCommentary.sequence_number == Ball.sequence_number),
            )
            .where((BallCommentary.id.is_(None)) | (BallCommentary.status == "pending"))
            .order_by(Ball.match_id.asc(), Ball.sequence_number.asc())
            .limit(max(1, min(limit, 100)))
        ).all()
        return [
            CommentaryJob(match_id=match_id, ball_id=ball_id, sequence_number=int(seq))
            for match_id, ball_id, seq in rows
        ]


def _load_job_context(
    db_mgr: DatabaseManager,
    job: CommentaryJob,
) -> tuple[bool, DeliveryCommentaryContext | None]:
    """Ensure idempotent commentary row exists and load verified delivery context.

    Returns (already_completed, delivery_context). Returns (False, None) if ball
    does not exist in PostgreSQL.
    """
    with db_mgr.create_session() as db:
        ball = db.get(Ball, job.ball_id)
        if ball is None or ball.match_id != job.match_id or ball.sequence_number != job.sequence_number:
            return False, None

        existing = db.scalar(
            select(BallCommentary).where(
                BallCommentary.match_id == job.match_id,
                BallCommentary.sequence_number == job.sequence_number,
            )
        )
        if existing is not None and existing.status == "completed":
            return True, None

        if existing is None:
            record = BallCommentary(
                match_id=job.match_id,
                ball_id=job.ball_id,
                sequence_number=job.sequence_number,
                status="pending",
                attempts=0,
            )
            db.add(record)
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                existing = db.scalar(
                    select(BallCommentary).where(
                        BallCommentary.match_id == job.match_id,
                        BallCommentary.sequence_number == job.sequence_number,
                    )
                )
                if existing is not None and existing.status == "completed":
                    return True, None

        match = (
            db.scalars(
                select(Match)
                .options(
                    joinedload(Match.innings).joinedload(Innings.batting_team),
                    joinedload(Match.innings).joinedload(Innings.bowling_team),
                )
                .where(Match.id == job.match_id)
            )
            .unique()
            .first()
        )
        if match is None:
            return False, None

        innings = next((inn for inn in match.innings if inn.id == ball.innings_id), None)
        if innings is None:
            return False, None

        balls_up_to_seq = list(
            db.scalars(
                select(Ball)
                .where(
                    Ball.innings_id == innings.id,
                    Ball.sequence_number <= ball.sequence_number,
                )
                .order_by(Ball.sequence_number.asc())
            ).all()
        )
        sc = calculate_scorecard(balls_up_to_seq)

        return (
            False,
            DeliveryCommentaryContext(
                match_id=match.id,
                competition_name=match.competition_name,
                batting_team=innings.batting_team.name,
                bowling_team=innings.bowling_team.name,
                innings_number=innings.innings_number,
                sequence_number=ball.sequence_number,
                over_number=ball.over_number,
                ball_in_over=ball.ball_in_over,
                striker=ball.striker_name,
                non_striker=ball.non_striker_name,
                bowler=ball.bowler_name,
                batsman_runs=ball.batsman_runs,
                extras=ball.extras,
                total_runs=ball.total_runs,
                extra_type=ball.extra_type,
                is_wicket=ball.is_wicket,
                wicket_type=ball.wicket_type,
                is_legal_delivery=ball.is_legal_delivery,
                is_simulated=ball.is_simulated,
                innings_score=sc.total_runs,
                innings_wickets=sc.wickets,
                innings_overs=sc.overs,
                dismissal_details=(
                    ball.dismissal_details
                    if isinstance(ball.dismissal_details, dict)
                    else None
                ),
            ),
        )


def _persist_completed(
    db_mgr: DatabaseManager,
    job: CommentaryJob,
    *,
    commentary_text: str,
    model_name: str,
    attempts: int,
) -> bool:
    """Persist completed commentary idempotently; return True if newly committed."""
    with db_mgr.create_session() as db:
        row = db.scalar(
            select(BallCommentary).where(
                BallCommentary.match_id == job.match_id,
                BallCommentary.sequence_number == job.sequence_number,
            )
        )
        if row is None:
            row = BallCommentary(
                match_id=job.match_id,
                ball_id=job.ball_id,
                sequence_number=job.sequence_number,
            )
            db.add(row)
        elif row.status == "completed":
            return False

        row.status = "completed"
        row.commentary = commentary_text
        row.model_name = model_name
        row.attempts = attempts
        row.error_category = None
        try:
            db.commit()
            return True
        except IntegrityError:
            db.rollback()
            existing = db.scalar(
                select(BallCommentary).where(
                    BallCommentary.match_id == job.match_id,
                    BallCommentary.sequence_number == job.sequence_number,
                )
            )
            if existing is not None and existing.status == "completed":
                return False
            raise


def _persist_failed(
    db_mgr: DatabaseManager,
    job: CommentaryJob,
    *,
    attempts: int,
    error_category: str,
) -> None:
    """Persist sanitized commentary failure status without overwriting completed text."""
    with db_mgr.create_session() as db:
        row = db.scalar(
            select(BallCommentary).where(
                BallCommentary.match_id == job.match_id,
                BallCommentary.sequence_number == job.sequence_number,
            )
        )
        if row is None:
            row = BallCommentary(
                match_id=job.match_id,
                ball_id=job.ball_id,
                sequence_number=job.sequence_number,
            )
            db.add(row)
        elif row.status == "completed":
            return

        row.status = "failed"
        row.attempts = attempts
        row.error_category = error_category[:64]
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return


class CommentaryWorker:
    """Bounded async queue worker generating one-line AI commentary per committed ball."""

    def __init__(
        self,
        db_manager: DatabaseManager = database_manager,
        event_hub: LiveEventHub = live_event_hub,
        ai_client: GeminiClient = gemini_client,
        *,
        queue_size: int = 100,
    ) -> None:
        self._db_manager = db_manager
        self._event_hub = event_hub
        self._ai_client = ai_client
        self._queue: asyncio.Queue[CommentaryJob] = asyncio.Queue(maxsize=queue_size)
        self._queued_keys: set[tuple[str, int]] = set()
        self._task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._settings_override: Settings | None = None

    def configure(self, settings: Settings) -> None:
        self._settings_override = settings
        if self._task is None or self._task.done():
            self._queue = asyncio.Queue(maxsize=settings.commentary_queue_size)

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def queue_depth(self) -> int:
        return self._queue.qsize()

    def enqueue(self, job: CommentaryJob) -> bool:
        """Non-blocking enqueue; returns False on duplicate or full queue."""
        key = (job.match_id, job.sequence_number)
        if key in self._queued_keys:
            return False
        try:
            self._queue.put_nowait(job)
        except asyncio.QueueFull:
            logger.warning(
                "Commentary queue full; skipping AI job for match '%s' seq=%d.",
                job.match_id,
                job.sequence_number,
            )
            return False
        self._queued_keys.add(key)
        return True

    async def start(self, settings: Settings | None = None) -> None:
        cfg = settings or get_settings()
        self.configure(cfg)
        async with self._lock:
            if self._task is not None and not self._task.done():
                return
            self._stop_event = asyncio.Event()
            self._task = asyncio.create_task(self._run_loop(), name="krikbuzz-commentary-worker")

    async def stop(self) -> None:
        async with self._lock:
            task = self._task
            self._task = None
            self._stop_event.set()
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._queued_keys.clear()

    async def process_job(self, job: CommentaryJob, settings: Settings | None = None) -> bool:
        """Process one commentary job with idempotency, retries, and post-commit broadcast."""
        cfg = settings or self._settings_override or get_settings()
        key = (job.match_id, job.sequence_number)
        try:
            try:
                already_completed, ctx = await asyncio.to_thread(
                    _load_job_context,
                    self._db_manager,
                    job,
                )
            except (DatabaseUnavailableError, SQLAlchemyError) as exc:
                logger.warning(
                    "Commentary context load failed for '%s' seq=%d (%s).",
                    job.match_id,
                    job.sequence_number,
                    type(exc).__name__,
                )
                return False

            if already_completed or ctx is None:
                return False

            # Never fabricate commentary when core delivery position data is invalid.
            if ctx.over_number < 0 or ctx.ball_in_over < 1:
                try:
                    await asyncio.to_thread(
                        _persist_failed,
                        self._db_manager,
                        job,
                        attempts=0,
                        error_category="invalid_delivery",
                    )
                    await self._event_hub.publish_commentary(
                        job.match_id,
                        build_commentary_status_event(
                            match_id=job.match_id,
                            sequence_number=job.sequence_number,
                            status="failed",
                            error_category="invalid_delivery",
                        ),
                    )
                except (DatabaseUnavailableError, SQLAlchemyError):
                    pass
                return False

            if cfg.gemini_api_key is None:
                try:
                    await asyncio.to_thread(
                        _persist_failed,
                        self._db_manager,
                        job,
                        attempts=0,
                        error_category="unavailable",
                    )
                    await self._event_hub.publish_commentary(
                        job.match_id,
                        build_commentary_status_event(
                            match_id=job.match_id,
                            sequence_number=job.sequence_number,
                            status="failed",
                            error_category="unavailable",
                        ),
                    )
                except (DatabaseUnavailableError, SQLAlchemyError):
                    pass
                return False

            system_prompt, user_prompt = build_commentary_prompts(ctx)
            last_category = "provider_error"
            attempts_done = 0

            for attempt in range(1, cfg.commentary_max_retries + 1):
                attempts_done = attempt
                try:
                    raw_text, model_name = await self._ai_client.generate_text(
                        system_instruction=system_prompt,
                        user_prompt=user_prompt,
                        max_output_tokens=80,
                        temperature=0.3,
                        settings=cfg,
                    )
                    line = sanitize_one_line_commentary(raw_text)
                    secret_val = cfg.gemini_api_key.get_secret_value()
                    if secret_val and secret_val in line:
                        logger.warning("Redacted unexpected secret echo from commentary output.")
                        last_category = "invalid_output"
                        break
                    if not line:
                        last_category = "empty_response"
                        break
                    committed = await asyncio.to_thread(
                        _persist_completed,
                        self._db_manager,
                        job,
                        commentary_text=line,
                        model_name=model_name,
                        attempts=attempts_done,
                    )
                    if committed:
                        event = build_commentary_event(
                            match_id=job.match_id,
                            sequence_number=job.sequence_number,
                            commentary=line,
                            model_name=model_name,
                        )
                        await self._event_hub.publish_commentary(job.match_id, event)
                    return committed
                except GeminiUnavailableError as exc:
                    last_category = exc.category
                    if cfg.gemini_api_key is None:
                        break
                except GeminiError as exc:
                    last_category = exc.category
                except (DatabaseUnavailableError, SQLAlchemyError) as exc:
                    logger.warning(
                        "Commentary persist failed for '%s' seq=%d (%s).",
                        job.match_id,
                        job.sequence_number,
                        type(exc).__name__,
                    )
                    return False

                if attempt < cfg.commentary_max_retries and not self._stop_event.is_set():
                    try:
                        await asyncio.wait_for(
                            self._stop_event.wait(),
                            timeout=cfg.commentary_retry_delay_seconds * attempt,
                        )
                        break
                    except asyncio.TimeoutError:
                        continue

            try:
                await asyncio.to_thread(
                    _persist_failed,
                    self._db_manager,
                    job,
                    attempts=attempts_done,
                    error_category=last_category,
                )
                await self._event_hub.publish_commentary(
                    job.match_id,
                    build_commentary_status_event(
                        match_id=job.match_id,
                        sequence_number=job.sequence_number,
                        status="failed",
                        error_category=last_category,
                    ),
                )
            except (DatabaseUnavailableError, SQLAlchemyError):
                pass
            return False
        finally:
            self._queued_keys.discard(key)

    async def _recover_pending_jobs(self) -> None:
        """Queue persisted deliveries left without commentary before restart (bounded)."""
        cfg = self._settings_override or get_settings()
        if not cfg.commentary_enabled or cfg.gemini_api_key is None:
            return
        try:
            pending = await asyncio.to_thread(_load_pending_jobs, self._db_manager, limit=25)
        except (DatabaseUnavailableError, SQLAlchemyError, OSError) as exc:
            logger.warning(
                "Pending commentary recovery query skipped (%s).",
                type(exc).__name__,
            )
            return
        queued = 0
        for job in pending:
            if self.enqueue(job):
                queued += 1
        if queued > 0:
            logger.info("Recovered %d pending delivery commentary job(s) from PostgreSQL.", queued)

    async def _run_loop(self) -> None:
        try:
            await self._recover_pending_jobs()
            while not self._stop_event.is_set():
                job = await self._queue.get()
                try:
                    await self.process_job(job)
                finally:
                    self._queue.task_done()
        except asyncio.CancelledError:
            raise


commentary_worker = CommentaryWorker()


def get_commentary_worker() -> CommentaryWorker:
    """Return the shared application CommentaryWorker."""
    return commentary_worker
