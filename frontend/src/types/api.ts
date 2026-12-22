export type HealthStatus =
  | "not_configured"
  | "configured_unverified"
  | "connected"
  | "disconnected";

export interface HealthResponse {
  status: "ok";
  service: string;
  environment: string;
  database: HealthStatus;
  redis: HealthStatus;
}

export type UserRole = "fan" | "admin";

export interface UserProfile {
  id: string;
  email: string;
  name: string;
  role: UserRole;
}

export interface AuthResponse {
  token: string;
  user: UserProfile;
}

export interface TeamSummary {
  id: string;
  name: string;
  short_name: string;
  logo_url: string | null;
}

export interface ExtrasBreakdown {
  wide: number;
  no_ball: number;
  bye: number;
  leg_bye: number;
  penalty: number;
  other: number;
  total: number;
}

export interface Scorecard {
  total_runs: number;
  batsman_runs: number;
  wickets: number;
  legal_balls: number;
  extras: number;
  extras_breakdown: ExtrasBreakdown;
  overs: string;
  run_rate: number;
}

export interface InningsScorecard {
  id: string;
  innings_number: number;
  batting_team: TeamSummary;
  bowling_team: TeamSummary;
  is_completed: boolean;
  striker: string | null;
  non_striker: string | null;
  bowler: string | null;
  target_runs: number | null;
  scorecard: Scorecard;
}

export interface MatchSummary {
  id: string;
  competition_name: string;
  venue: string;
  home_team: TeamSummary;
  away_team: TeamSummary;
  batting_team: TeamSummary | null;
  match_status: "scheduled" | "live" | "completed";
  current_innings: number;
  score: number;
  wickets: number;
  legal_balls: number;
  extras: number;
  extras_breakdown: ExtrasBreakdown;
  overs: string;
  run_rate: number;
  scheduled_at: string;
}

export interface MatchDetail extends MatchSummary {
  bowling_team: TeamSummary | null;
  overs_limit: number;
  current_scorecard: Scorecard | null;
  innings: InningsScorecard[];
  created_at: string;
  updated_at: string;
}

export interface BallEvent {
  type?: "ball";
  seq?: number;
  id: string;
  match_id: string;
  innings_id: string;
  innings_number: number;
  sequence_number: number;
  over_number: number;
  ball_in_over: number;
  striker: string | null;
  non_striker: string | null;
  batter: string | null;
  bowler: string | null;
  batsman_runs: number;
  extras: number;
  total_runs: number;
  extra_type: string | null;
  is_wicket: boolean;
  wicket_type: string | null;
  is_legal_delivery: boolean;
  is_simulated: boolean;
  dismissal_details: Record<string, unknown> | null;
  created_at: string;
}

export interface CommentaryItem {
  id: string;
  match_id: string;
  ball_id: string;
  sequence_number: number;
  status: "pending" | "completed" | "failed";
  commentary: string | null;
  model_name: string | null;
  attempts: number;
  error_category: string | null;
  created_at: string;
  updated_at: string;
}

export interface PredictionItem {
  id: string;
  match_id: string;
  innings_id: string;
  innings_number: number;
  user_id: string;
  target_over_number: number;
  predicted_runs: number;
  actual_runs: number | null;
  points_awarded: number;
  status: "pending" | "scored" | "void";
  scored_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface PredictionListResponse {
  match_id: string;
  current_innings_number: number | null;
  open_target_over_number: number | null;
  predictions: PredictionItem[];
}

export interface LeaderboardEntry {
  rank: number;
  user_id: string;
  user_name: string;
  total_points: number;
  scored_predictions: number;
  exact_hits: number;
}

export interface LeaderboardResponse {
  match_id: string | null;
  entries: LeaderboardEntry[];
}

export interface ChatMessageItem {
  id: string;
  match_id: string;
  user_id: string;
  user_name: string;
  user_role: UserRole;
  body: string;
  moderation_status: "approved" | "flagged" | "removed";
  moderation_reason: string | null;
  created_at: string;
}

export interface SimulateResponse {
  match_id: string;
  action: "step" | "start" | "pause" | "stop";
  simulator_state: "running" | "paused" | "stopped";
  generated: boolean;
  ball: BallEvent | null;
  scorecard: Scorecard | null;
  detail: string;
}

export interface AdminOverviewResponse {
  simulator_state: "running" | "paused" | "stopped";
  database_connected: boolean;
  redis_connected: boolean;
  gemini_configured: boolean;
  websocket_connections: number;
  total_matches: number;
  total_users: number;
  total_predictions: number;
  total_chat_messages: number;
  flagged_or_removed_messages: ChatMessageItem[];
}
