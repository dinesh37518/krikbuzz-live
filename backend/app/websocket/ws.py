"""WebSocket endpoint implementing ticket auth and race-safe missed-ball replay."""

import asyncio
import logging
from typing import Any
from uuid import UUID

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, status
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from app.db.session import DatabaseUnavailableError, database_manager
from app.models.ball import Ball
from app.models.innings import Innings
from app.models.match import Match
from app.models.user import User
from app.services.matches import to_ball_response
from app.websocket.hub import MaxConnectionsExceededError, build_ball_event, live_event_hub
from app.websocket.tickets import ws_ticket_store

logger = logging.getLogger(__name__)

router = APIRouter()

_ALLOWED_ROLES = frozenset({"fan", "admin"})


def _load_active_user_role(user_id: UUID) -> str | None:
    with database_manager.create_session() as db:
        user = db.get(User, user_id)
        if user is None or not user.is_active:
            return None
        return user.role


def _match_exists(match_id: str) -> bool:
    with database_manager.create_session() as db:
        return db.scalar(select(Match.id).where(Match.id == match_id)) is not None


def _fetch_replay_batch(match_id: str, since: int) -> tuple[int, list[dict[str, Any]]]:
    """Read high-water mark and all persisted balls with since < seq <= high_water_mark."""
    with database_manager.create_session() as db:
        hwm_raw = db.scalar(
            select(func.max(Ball.sequence_number)).where(Ball.match_id == match_id)
        )
        high_water_mark = int(hwm_raw) if hwm_raw is not None else 0
        if high_water_mark <= since:
            return high_water_mark, []

        rows = db.execute(
            select(Ball, Innings.innings_number)
            .join(Innings, Ball.innings_id == Innings.id)
            .where(
                Ball.match_id == match_id,
                Ball.sequence_number > since,
                Ball.sequence_number <= high_water_mark,
            )
            .order_by(Ball.sequence_number.asc())
        ).all()

        return high_water_mark, [
            build_ball_event(to_ball_response(ball, innings_number))
            for ball, innings_number in rows
        ]


def _fetch_gap_range(match_id: str, after_seq: int, before_seq: int) -> list[dict[str, Any]]:
    """Backfill missed deliveries strictly between after_seq and before_seq from PostgreSQL."""
    with database_manager.create_session() as db:
        rows = db.execute(
            select(Ball, Innings.innings_number)
            .join(Innings, Ball.innings_id == Innings.id)
            .where(
                Ball.match_id == match_id,
                Ball.sequence_number > after_seq,
                Ball.sequence_number < before_seq,
            )
            .order_by(Ball.sequence_number.asc())
        ).all()
        return [
            build_ball_event(to_ball_response(ball, innings_number))
            for ball, innings_number in rows
        ]


async def _emit_ordered_event(
    websocket: WebSocket,
    match_id: str,
    event: dict[str, Any],
    last_sent_seq: int,
    *,
    allow_gap_backfill: bool,
) -> int:
    """Send event if newer than last_sent_seq, backfilling or surfacing any sequence gap."""
    event_type = event.get("type")
    if event_type != "ball":
        await websocket.send_json(event)
        return last_sent_seq

    raw_seq = event.get("seq")
    if not isinstance(raw_seq, int):
        await websocket.send_json(event)
        return last_sent_seq

    if raw_seq <= last_sent_seq:
        return last_sent_seq

    expected_seq = last_sent_seq + 1
    if raw_seq > expected_seq:
        if allow_gap_backfill:
            try:
                backfill = await asyncio.to_thread(
                    _fetch_gap_range,
                    match_id,
                    last_sent_seq,
                    raw_seq,
                )
            except (DatabaseUnavailableError, SQLAlchemyError) as exc:
                logger.warning(
                    "Gap backfill failed for match '%s' (%s).",
                    match_id,
                    type(exc).__name__,
                )
                backfill = []
            for missed in backfill:
                missed_seq = missed["seq"]
                if missed_seq <= last_sent_seq:
                    continue
                if missed_seq > last_sent_seq + 1:
                    logger.warning(
                        "Sequence gap detected on match '%s': expected=%d received=%d",
                        match_id,
                        last_sent_seq + 1,
                        missed_seq,
                    )
                    await websocket.send_json(
                        {
                            "type": "gap",
                            "match_id": match_id,
                            "expected_seq": last_sent_seq + 1,
                            "received_seq": missed_seq,
                        }
                    )
                await websocket.send_json(missed)
                last_sent_seq = missed_seq

        if raw_seq > last_sent_seq + 1:
            logger.warning(
                "Sequence gap detected on match '%s': expected=%d received=%d",
                match_id,
                last_sent_seq + 1,
                raw_seq,
            )
            await websocket.send_json(
                {
                    "type": "gap",
                    "match_id": match_id,
                    "expected_seq": last_sent_seq + 1,
                    "received_seq": raw_seq,
                }
            )

    await websocket.send_json(event)
    return raw_seq


@router.websocket("/ws")
async def match_websocket(websocket: WebSocket) -> None:
    """Live match WebSocket endpoint: /ws?matchId={id}&since={seq}&ticket={ticket}."""
    match_id = (websocket.query_params.get("matchId") or "").strip()
    raw_since = websocket.query_params.get("since", "0")
    ticket = websocket.query_params.get("ticket")

    if not match_id or len(match_id) > 100:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Invalid matchId.")
        return

    try:
        since = int(raw_since)
    except ValueError:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Invalid since.")
        return
    if since < 0:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Invalid since.")
        return

    record = await ws_ticket_store.consume(ticket, match_id=match_id)
    if record is None:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Unauthorized.")
        return

    try:
        role = await asyncio.to_thread(_load_active_user_role, record.user_id)
        if role not in _ALLOWED_ROLES:
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Unauthorized.")
            return
        if not await asyncio.to_thread(_match_exists, match_id):
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Match not found.")
            return
    except (DatabaseUnavailableError, SQLAlchemyError) as exc:
        logger.warning("WS handshake DB error (%s).", type(exc).__name__)
        await websocket.close(code=status.WS_1011_INTERNAL_ERROR, reason="Database unavailable.")
        return

    await websocket.accept()

    try:
        sub = await live_event_hub.subscribe(match_id)
    except MaxConnectionsExceededError:
        await websocket.close(
            code=status.WS_1013_TRY_AGAIN_LATER,
            reason="Connection limit reached.",
        )
        return

    logger.info("WS client connected to match '%s' (since=%d).", match_id, since)
    last_sent_seq = since
    disconnect_task: asyncio.Task[str] | None = None

    try:
        # Step 2–5: Already subscribed! Now read HWM and replay missed persisted balls.
        try:
            _hwm, replay_events = await asyncio.to_thread(_fetch_replay_batch, match_id, since)
        except (DatabaseUnavailableError, SQLAlchemyError) as exc:
            logger.warning("WS replay failed for match '%s' (%s).", match_id, type(exc).__name__)
            await websocket.close(
                code=status.WS_1011_INTERNAL_ERROR,
                reason="Replay unavailable.",
            )
            return

        # Step 6: Send missed persisted deliveries in ascending sequence order.
        for event in replay_events:
            last_sent_seq = await _emit_ordered_event(
                websocket,
                match_id,
                event,
                last_sent_seq,
                allow_gap_backfill=False,
            )

        # Step 7–8: Drain buffered live events in ascending seq order, de-duplicating replay overlap.
        buffered: dict[int, dict[str, Any]] = {}
        non_ball_buffered: list[dict[str, Any]] = []
        while True:
            try:
                queued_event = sub.queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            seq_val = queued_event.get("seq")
            if queued_event.get("type") == "ball" and isinstance(seq_val, int):
                if seq_val > last_sent_seq:
                    buffered[seq_val] = queued_event
            else:
                non_ball_buffered.append(queued_event)

        for seq_val in sorted(buffered):
            last_sent_seq = await _emit_ordered_event(
                websocket,
                match_id,
                buffered[seq_val],
                last_sent_seq,
                allow_gap_backfill=True,
            )

        for non_ball_event in non_ball_buffered:
            await websocket.send_json(non_ball_event)

        # Step 9: Stream live events until client disconnects, slow-client overflow, or shutdown.
        disconnect_task = asyncio.create_task(websocket.receive_text())
        while not sub.overflowed.is_set():
            queue_task = asyncio.create_task(sub.queue.get())
            overflow_task = asyncio.create_task(sub.overflowed.wait())
            done, pending = await asyncio.wait(
                {queue_task, overflow_task, disconnect_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                if task is not disconnect_task:
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass

            if disconnect_task in done:
                try:
                    disconnect_task.result()
                except WebSocketDisconnect:
                    break
                # Ignore unsolicited text frames from clients and keep listening.
                disconnect_task = asyncio.create_task(websocket.receive_text())
                if queue_task not in done:
                    continue

            if overflow_task in done and sub.overflowed.is_set():
                await websocket.close(
                    code=status.WS_1013_TRY_AGAIN_LATER,
                    reason="Slow client disconnected.",
                )
                break

            if queue_task in done:
                event = queue_task.result()
                last_sent_seq = await _emit_ordered_event(
                    websocket,
                    match_id,
                    event,
                    last_sent_seq,
                    allow_gap_backfill=True,
                )

        if sub.overflowed.is_set():
            try:
                await websocket.close(
                    code=status.WS_1013_TRY_AGAIN_LATER,
                    reason="Slow client disconnected.",
                )
            except RuntimeError:
                pass
    except WebSocketDisconnect:
        pass
    finally:
        if disconnect_task is not None and not disconnect_task.done():
            disconnect_task.cancel()
            try:
                await disconnect_task
            except (asyncio.CancelledError, WebSocketDisconnect):
                pass
        await live_event_hub.unsubscribe(match_id, sub)
        logger.info("WS client disconnected from match '%s'.", match_id)
