"""Background asyncio worker driving the always-live demo cricket simulator."""

import asyncio
from collections.abc import Callable
import logging
from typing import Literal

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.session import DatabaseManager, DatabaseUnavailableError, database_manager
from app.services.matches import MatchNotFoundError, to_ball_response
from app.services.innings_summary import generate_innings_summary
from app.services.predictions import ScoredPredictionEvent, score_completed_overs
from app.services.simulator import DEMO_MATCH_ID, SimulationStepResult, generate_next_demo_ball
from app.websocket.hub import LiveEventHub, build_ball_event, live_event_hub
from app.workers.commentary import CommentaryJob, CommentaryWorker, commentary_worker

logger = logging.getLogger(__name__)

SimulatorState = Literal["running", "paused", "stopped"]
StepExecutor = Callable[[Session, float], SimulationStepResult | None]


def _default_step_executor(session: Session, interval_seconds: float) -> SimulationStepResult | None:
    return generate_next_demo_ball(
        session,
        DEMO_MATCH_ID,
        min_interval_seconds=interval_seconds,
        allow_scheduled_start=False,
    )


class DemoSimulatorWorker:
    """Single-task asyncio loop executing non-blocking demo ball generation."""

    def __init__(
        self,
        db_manager: DatabaseManager = database_manager,
        step_executor: StepExecutor | None = None,
        event_hub: LiveEventHub = live_event_hub,
        commentary_queue: CommentaryWorker = commentary_worker,
    ) -> None:
        self._db_manager = db_manager
        self._step_executor: StepExecutor = step_executor or _default_step_executor
        self._event_hub = event_hub
        self._commentary_queue = commentary_queue
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._paused = False
        self._interval_seconds = 3.0
        self._max_retries = 3
        self._retry_delay_seconds = 0.5

    @property
    def state(self) -> SimulatorState:
        """Return honest worker lifecycle state."""
        if self._task is None or self._task.done():
            return "stopped"
        return "paused" if self._paused else "running"

    @property
    def is_running(self) -> bool:
        return self.state == "running"

    async def start(self, settings: Settings | None = None) -> bool:
        """Start the singleton background task if not already running.

        Returns True if a new task was started, False if already active or unpaused.
        """
        cfg = settings or get_settings()
        self._interval_seconds = cfg.simulator_interval_seconds
        self._max_retries = cfg.simulator_max_retries
        self._retry_delay_seconds = cfg.simulator_retry_delay_seconds

        async with self._lock:
            self._paused = False
            if self._task is not None and not self._task.done():
                return False

            self._stop_event = asyncio.Event()
            self._task = asyncio.create_task(self._run_loop(), name="krikbuzz-demo-simulator")
            logger.info("Demo simulator worker started (interval=%.2fs).", self._interval_seconds)
            return True

    async def pause(self) -> None:
        """Pause generation while keeping the worker task managed cleanly."""
        async with self._lock:
            self._paused = True

    async def stop(self) -> None:
        """Signal the loop to stop and wait cleanly for shutdown."""
        async with self._lock:
            task = self._task
            self._task = None
            self._paused = False
            self._stop_event.set()

        if task is not None and not task.done():
            try:
                await asyncio.wait_for(task, timeout=5.0)
            except asyncio.TimeoutError:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            logger.info("Demo simulator worker stopped cleanly.")

    def run_single_step_sync(self, *, min_interval_seconds: float | None = None) -> SimulationStepResult | None:
        """Execute one synchronous database step with rollback on error."""
        with self._db_manager.create_session() as session:
            try:
                if min_interval_seconds is None:
                    return generate_next_demo_ball(
                        session,
                        DEMO_MATCH_ID,
                        min_interval_seconds=None,
                        allow_scheduled_start=True,
                    )
                return self._step_executor(session, min_interval_seconds)
            except Exception:
                session.rollback()
                raise

    async def _run_with_retries(self) -> SimulationStepResult | None:
        for attempt in range(1, self._max_retries + 1):
            try:
                return await asyncio.to_thread(
                    self.run_single_step_sync,
                    min_interval_seconds=self._interval_seconds,
                )
            except MatchNotFoundError:
                logger.warning("Demo match '%s' not found; skipping simulator tick.", DEMO_MATCH_ID)
                return None
            except (DatabaseUnavailableError, SQLAlchemyError, OSError) as exc:
                logger.warning(
                    "Demo simulator tick failed (attempt %d/%d): %s",
                    attempt,
                    self._max_retries,
                    type(exc).__name__,
                )
                if attempt < self._max_retries and not self._stop_event.is_set():
                    try:
                        await asyncio.wait_for(
                            self._stop_event.wait(),
                            timeout=self._retry_delay_seconds * attempt,
                        )
                        return None
                    except asyncio.TimeoutError:
                        continue
                return None
        return None

    def _score_completed_overs_sync(self, match_id: str) -> list[ScoredPredictionEvent]:
        with self._db_manager.create_session() as session:
            try:
                return score_completed_overs(session, match_id)
            except (DatabaseUnavailableError, SQLAlchemyError) as exc:
                session.rollback()
                logger.warning("Prediction scoring failed (%s).", type(exc).__name__)
                return []

    async def _generate_innings_summary_bg(self, match_id: str, innings_number: int) -> None:
        try:
            with self._db_manager.create_session() as session:
                await generate_innings_summary(session, match_id, innings_number)
        except Exception as exc:
            logger.warning(
                "Async innings summary failed for '%s' inn=%d (%s).",
                match_id,
                innings_number,
                type(exc).__name__,
            )

    async def _run_loop(self) -> None:
        try:
            while not self._stop_event.is_set():
                if not self._paused:
                    result = await self._run_with_retries()
                    if result is not None:
                        # Only published AFTER generate_next_demo_ball commits to PostgreSQL.
                        event = build_ball_event(
                            to_ball_response(result.ball, result.innings_number)
                        )
                        await self._event_hub.publish_ball(result.ball.match_id, event)
                        # Score any newly completed overs and notify live subscribers.
                        scored_events = await asyncio.to_thread(
                            self._score_completed_overs_sync,
                            result.ball.match_id,
                        )
                        for scored in scored_events:
                            await self._event_hub.publish_event(
                                scored.match_id,
                                {
                                    "type": "prediction_scored",
                                    "event_id": (
                                        f"prediction_scored:{scored.match_id}:"
                                        f"{scored.innings_number}:{scored.target_over_number}"
                                    ),
                                    "match_id": scored.match_id,
                                    "innings": scored.innings_number,
                                    "over": scored.over,
                                    "actual_runs": scored.actual_runs,
                                    "actual_bucket": scored.actual_bucket,
                                    "scored_count": scored.scored_count,
                                },
                            )
                        # Enqueue non-blocking AI commentary AFTER ball commit & WS publish.
                        if get_settings().commentary_enabled:
                            self._commentary_queue.enqueue(
                                CommentaryJob(
                                    match_id=result.ball.match_id,
                                    ball_id=result.ball.id,
                                    sequence_number=result.ball.sequence_number,
                                )
                            )
                        if result.innings_completed:
                            asyncio.create_task(
                                self._generate_innings_summary_bg(
                                    result.ball.match_id,
                                    result.innings_number,
                                )
                            )
                        if result.match_completed:
                            logger.info("Demo match '%s' completed; simulator pausing.", DEMO_MATCH_ID)
                            self._paused = True

                try:
                    await asyncio.wait_for(
                        self._stop_event.wait(),
                        timeout=self._interval_seconds,
                    )
                except asyncio.TimeoutError:
                    continue
        except asyncio.CancelledError:
            raise


demo_simulator_worker = DemoSimulatorWorker()


def get_demo_simulator_worker() -> DemoSimulatorWorker:
    """Return the shared singleton DemoSimulatorWorker."""
    return demo_simulator_worker
