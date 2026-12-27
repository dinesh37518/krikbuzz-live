import type { BallEvent, ChatMessageItem } from "../types/api";

export type DeliveryEventKind =
  | "wicket"
  | "six"
  | "four"
  | "no_ball"
  | "wide"
  | "three_runs"
  | "two_runs"
  | "one_run"
  | "dot"
  | "bye"
  | "leg_bye"
  | "penalty"
  | "other_runs";

export interface DerivedInningsScore {
  runs: number;
  wickets: number;
  overs: string;
}

export interface DeliveryEventMeta {
  kind: DeliveryEventKind;
  badge: string;
  label: string;
  sublabel: string;
}

export interface ChatTimelineMessageEntry {
  entryType: "message";
  key: string;
  timestampMs: number;
  message: ChatMessageItem;
}

export interface ChatTimelineBallEntry {
  entryType: "ball_event";
  key: string;
  timestampMs: number;
  sequenceNumber: number;
  ball: BallEvent;
  event: DeliveryEventMeta;
  scoreAfterBall: DerivedInningsScore | null;
}

export type ChatTimelineEntry = ChatTimelineMessageEntry | ChatTimelineBallEntry;

function formatWicketType(wicketType: string | null): string | null {
  if (!wicketType) return null;
  return wicketType.replace(/_/g, " ").trim().toUpperCase();
}

function formatRunDetail(runs: number): string {
  return runs === 1 ? "1 run added" : `${runs} runs added`;
}

/**
 * Classify a genuine persisted delivery into one of the supported visual event kinds.
 * Never invents events or parses chat text.
 */
export function classifyDeliveryEvent(ball: BallEvent): DeliveryEventMeta {
  if (ball.is_wicket) {
    const dismissal = formatWicketType(ball.wicket_type);
    const extraTag =
      ball.extra_type === "wide"
        ? " · Wide"
        : ball.extra_type === "no_ball"
          ? " · No Ball"
          : "";
    return {
      kind: "wicket",
      badge: "W",
      label: "WICKET!",
      sublabel: `${dismissal ? `OUT (${dismissal})` : "OUT"}${extraTag}${
        ball.total_runs > 0 ? ` · ${formatRunDetail(ball.total_runs)}` : ""
      }`,
    };
  }

  if (ball.extra_type === "no_ball") {
    const batNote =
      ball.batsman_runs === 6
        ? "Six off bat"
        : ball.batsman_runs === 4
          ? "Four off bat"
          : ball.batsman_runs > 0
            ? `${ball.batsman_runs} off bat`
            : "Illegal delivery";
    return {
      kind: "no_ball",
      badge: "NB",
      label: "NO BALL",
      sublabel: `${batNote} · ${formatRunDetail(ball.total_runs)}`,
    };
  }

  if (ball.extra_type === "wide") {
    return {
      kind: "wide",
      badge: "WD",
      label: "WIDE",
      sublabel: `Extra delivery · ${formatRunDetail(ball.total_runs)}`,
    };
  }

  if (ball.extra_type === "bye") {
    return {
      kind: "bye",
      badge: `B${ball.extras}`,
      label: ball.extras === 1 ? "1 BYE" : `${ball.extras} BYES`,
      sublabel: `Extra · ${formatRunDetail(ball.total_runs)}`,
    };
  }

  if (ball.extra_type === "leg_bye") {
    return {
      kind: "leg_bye",
      badge: `LB${ball.extras}`,
      label: ball.extras === 1 ? "1 LEG BYE" : `${ball.extras} LEG BYES`,
      sublabel: `Extra · ${formatRunDetail(ball.total_runs)}`,
    };
  }

  if (ball.extra_type === "penalty") {
    return {
      kind: "penalty",
      badge: `P${ball.extras}`,
      label: "PENALTY RUNS",
      sublabel: formatRunDetail(ball.total_runs),
    };
  }

  if (ball.batsman_runs === 6) {
    return {
      kind: "six",
      badge: "6",
      label: "SIX!",
      sublabel: "Maximum · 6 runs",
    };
  }

  if (ball.batsman_runs === 4) {
    return {
      kind: "four",
      badge: "4",
      label: "FOUR!",
      sublabel: "Boundary · 4 runs",
    };
  }

  if (ball.total_runs === 0) {
    return {
      kind: "dot",
      badge: "•",
      label: "DOT BALL",
      sublabel: "No run",
    };
  }

  if (ball.total_runs === 1) {
    return {
      kind: "one_run",
      badge: "1",
      label: "1 RUN",
      sublabel: "Single taken",
    };
  }

  if (ball.total_runs === 2) {
    return {
      kind: "two_runs",
      badge: "2",
      label: "2 RUNS",
      sublabel: "Two runs taken",
    };
  }

  if (ball.total_runs === 3) {
    return {
      kind: "three_runs",
      badge: "3",
      label: "3 RUNS",
      sublabel: "Three runs taken",
    };
  }

  return {
    kind: "other_runs",
    badge: String(ball.total_runs),
    label: `${ball.total_runs} RUNS`,
    sublabel: formatRunDetail(ball.total_runs),
  };
}

function parseTimestampMs(raw: string | undefined): number {
  if (!raw) return 0;
  const parsed = Date.parse(raw);
  return Number.isFinite(parsed) ? parsed : 0;
}

/**
 * Build a strictly deduplicated, chronologically ordered chat timeline combining
 * genuine user chat messages and authoritative persisted delivery events.
 *
 * Deduplication guarantees:
 * - User messages are deduplicated by `message.id`.
 * - Delivery events are scoped to `matchId` and deduplicated by both `sequence_number`
 *   and delivery `id`, ensuring WebSocket reconnect/replay never creates duplicate cards.
 * - Running score after each ball is computed only when that innings' deliveries start
 *   from the beginning of the innings (over 0, ball <= 1) so partial histories never
 *   display misleading subtotals.
 */
export function buildChatTimeline(
  messages: ChatMessageItem[],
  balls: BallEvent[],
  matchId: string,
): ChatTimelineEntry[] {
  // 1. Deduplicate deliveries scoped strictly to this match.
  const seenBallIds = new Set<string>();
  const ballBySeq = new Map<number, BallEvent>();
  for (const ball of balls) {
    if (ball.match_id && ball.match_id !== matchId) {
      continue;
    }
    const seq = typeof ball.seq === "number" ? ball.seq : ball.sequence_number;
    if (!Number.isFinite(seq) || seq <= 0) {
      continue;
    }
    if (ball.id && seenBallIds.has(ball.id)) {
      continue;
    }
    if (ballBySeq.has(seq)) {
      continue;
    }
    if (ball.id) {
      seenBallIds.add(ball.id);
    }
    ballBySeq.set(seq, { ...ball, sequence_number: seq });
  }

  const orderedBalls = Array.from(ballBySeq.values()).sort(
    (a, b) => a.sequence_number - b.sequence_number,
  );

  // 2. Compute authentic cumulative innings scores strictly from full persisted history.
  const scoreBySeq = new Map<number, DerivedInningsScore>();
  const inningsTotals = new Map<
    number,
    { runs: number; wickets: number; legalBalls: number; completeFromStart: boolean }
  >();
  for (const ball of orderedBalls) {
    let state = inningsTotals.get(ball.innings_number);
    if (!state) {
      state = {
        runs: 0,
        wickets: 0,
        legalBalls: 0,
        completeFromStart: ball.over_number === 0 && ball.ball_in_over <= 1,
      };
      inningsTotals.set(ball.innings_number, state);
    }
    state.runs += ball.total_runs;
    if (ball.is_wicket) {
      state.wickets += 1;
    }
    if (ball.is_legal_delivery) {
      state.legalBalls += 1;
    }
    if (state.completeFromStart) {
      scoreBySeq.set(ball.sequence_number, {
        runs: state.runs,
        wickets: state.wickets,
        overs: `${Math.floor(state.legalBalls / 6)}.${state.legalBalls % 6}`,
      });
    }
  }

  // 3. Deduplicate chat messages by message ID and match ID, keeping newest moderation_rev.
  const msgById = new Map<string, ChatMessageItem>();

  for (const message of messages) {
    if (message.match_id && message.match_id !== matchId) {
      continue;
    }
    if (!message.id) {
      continue;
    }
    const existing = msgById.get(message.id);
    if (!existing) {
      msgById.set(message.id, message);
      continue;
    }
    const existingRev = existing.moderation_rev;
    const candidateRev = message.moderation_rev;
    if (typeof existingRev === "number" && typeof candidateRev === "number") {
      if (candidateRev > existingRev) {
        msgById.set(message.id, message);
      } else if (
        candidateRev === existingRev &&
        !(
          existing.moderation_status === "approved" &&
          (message.moderation_status === "pending_review" ||
            message.moderation_status === "rejected")
        )
      ) {
        msgById.set(message.id, message);
      }
    } else if (typeof candidateRev === "number") {
      msgById.set(message.id, message);
    } else if (
      typeof existingRev !== "number" &&
      !(
        existing.moderation_status === "approved" &&
        (message.moderation_status === "pending_review" ||
          message.moderation_status === "rejected")
      )
    ) {
      msgById.set(message.id, message);
    }
  }

  const entries: ChatTimelineEntry[] = [];
  for (const message of msgById.values()) {
    entries.push({
      entryType: "message",
      key: `msg:${matchId}:${message.id}`,
      timestampMs: parseTimestampMs(message.created_at),
      message,
    });
  }

  for (const ball of orderedBalls) {
    const stableDeliveryId = ball.id ? `${ball.id}` : `seq-${ball.sequence_number}`;
    entries.push({
      entryType: "ball_event",
      key: `ball:${matchId}:${ball.sequence_number}:${stableDeliveryId}`,
      timestampMs: parseTimestampMs(ball.created_at),
      sequenceNumber: ball.sequence_number,
      ball,
      event: classifyDeliveryEvent(ball),
      scoreAfterBall: scoreBySeq.get(ball.sequence_number) ?? null,
    });
  }

  entries.sort((a, b) => {
    if (
      a.entryType === "message" &&
      b.entryType === "message" &&
      typeof a.message.seq === "number" &&
      typeof b.message.seq === "number" &&
      a.message.seq !== b.message.seq
    ) {
      return a.message.seq - b.message.seq;
    }
    if (a.timestampMs !== b.timestampMs) {
      return a.timestampMs - b.timestampMs;
    }
    if (a.entryType === "ball_event" && b.entryType === "ball_event") {
      return a.sequenceNumber - b.sequenceNumber;
    }
    if (a.entryType !== b.entryType) {
      return a.entryType === "message" ? -1 : 1;
    }
    return a.key.localeCompare(b.key);
  });

  return entries;
}
