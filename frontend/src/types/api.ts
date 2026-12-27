export type HealthStatus =
  | "not_configured"
  | "configured_unverified"
  | "connected"
  | "disconnected";

export type RedisHealthStatus =
  | "not_configured"
  | "configured_unverified"
  | "connected"
  | "reconnecting"
  | "degraded"
  | "unavailable"
  | "disconnected";

export interface HealthResponse {
  status: "ok" | "degraded";
  service: string;
  environment: string;
  database: HealthStatus;
  redis: RedisHealthStatus;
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

export type PredictionBucket = "0-5" | "6-10" | "11+";

export interface PredictionItem {
  id: string;
  match_id: string;
  innings_id: string;
  innings: number;
  over: number;
  user_id: string;
  bucket: PredictionBucket;
  actual_runs: number | null;
  actual_bucket: PredictionBucket | null;
  points_awarded: number;
  status: "pending" | "scored" | "void";
  scored_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface PredictionListResponse {
  match_id: string;
  current_innings: number | null;
  open_over: number | null;
  predictions: PredictionItem[];
}

export interface LeaderboardEntry {
  rank: number;
  user_id: string;
  user_name: string;
  total_points: number;
  scored_predictions: number;
  exact_hits: number;
  adjacent_hits?: number;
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
  moderation_status: "approved" | "pending_review" | "flagged" | "rejected" | "removed";
  moderation_reason: string | null;
  reviewed_by: string | null;
  reviewed_at: string | null;
  created_at: string;
  seq?: number | null;
  moderation_rev?: number | null;
}

export interface ChatRemovalTombstone {
  id: string;
  moderation_rev: number;
}

export interface ChatHistoryResponse {
  match_id: string;
  messages: ChatMessageItem[];
  has_more?: boolean;
  has_more_messages?: boolean;
  has_more_mod_changes?: boolean;
  oldest_seq?: number | null;
  latest_seq?: number | null;
  latest_mod_rev?: number | null;
  removed_message_ids?: string[];
  removed_tombstones?: ChatRemovalTombstone[];
  cursor_supported?: boolean;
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

export type ModerationQueueStatusFilter =
  | "all"
  | "pending_review"
  | "flagged"
  | "rejected"
  | "removed"
  | "approved";

export interface ModerationQueueResponse {
  items: ChatMessageItem[];
  total: number;
  pending_review_count: number;
  page: number;
  page_size: number;
  has_more: boolean;
  status_filter: ModerationQueueStatusFilter;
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
  pending_review_count?: number;
  moderation_queue_total?: number;
  flagged_or_removed_messages: ChatMessageItem[];
}

export type ExternalMatchStatus =
  | "live"
  | "upcoming"
  | "completed"
  | "abandoned"
  | "postponed"
  | "unknown";
export type ExternalMatchFormat = "TEST" | "ODI" | "LIST_A" | "T20" | "T10" | "OTHER";
export type ExternalMatchCategory = "international" | "domestic" | "franchise" | "other";
export type StatusConfidence = "verified" | "low" | "unverified";
export type FreshnessStatus = "FRESH" | "DELAYED" | "STALE" | "UNKNOWN";

export interface ExternalTeam {
  name: string;
  short_name: string | null;
  logo_url: string | null;
  is_placeholder?: boolean;
}

export interface ExternalInningsScore {
  inning: string;
  runs: number | null;
  wickets: number | null;
  overs: string | null;
}

export interface ExternalMatch {
  id: string;
  provider: string;
  provider_match_id: string;
  name: string;
  match_status: ExternalMatchStatus;
  status_text: string | null;
  match_format: ExternalMatchFormat;
  category: ExternalMatchCategory;
  is_womens: boolean;
  tournament_name: string | null;
  country: string | null;
  venue: string | null;
  scheduled_at: string | null;
  home_team: ExternalTeam;
  away_team: ExternalTeam;
  scores: ExternalInningsScore[];
  target_runs: number | null;
  toss_info: string | null;
  result_summary: string | null;
  winner: string | null;
  source_updated_at: string | null;
  source_endpoint?: string | null;
  last_provider_fetch_at?: string | null;
  last_successful_sync_at?: string | null;
  provider_updated_at?: string | null;
  is_stale?: boolean;
  data_age_seconds?: number | null;
  freshness_status?: FreshnessStatus;
  status_confidence?: StatusConfidence;
  status_reason?: string | null;
  match_number_label?: string | null;
  series_match_number?: number | null;
  series_total_matches?: number | null;
  series_position_in_cache?: number | null;
  series_listed_count?: number | null;
  series_display_label?: string | null;
  scheduled_has_time?: boolean;
  raw_status?: Record<string, unknown>;
}

export interface ProviderStatus {
  provider: string;
  is_configured: boolean;
  status: "not_configured" | "idle" | "healthy" | "stale" | "rate_limited" | "unavailable";
  attribution: string;
  last_live_sync_at: string | null;
  last_fixture_sync_at: string | null;
  last_completed_sync_at: string | null;
  hits_today: number | null;
  hits_limit: number | null;
  error_category: string | null;
  cached_match_count: number;
  unverified_count?: number;
  retry_after_seconds: number | null;
  persistence_mode: "database" | "memory";
  scorecard_hit_cost?: number;
  scorecard_min_remaining_hits?: number;
  live_stale_seconds?: number;
  last_attempted_fetch_at?: string | null;
  next_live_refresh_at?: string | null;
  current_refresh_interval_seconds?: number | null;
  scheduler_state?: "running" | "idle" | "stopped" | "paused_quota" | "backing_off";
  live_match_count?: number;
  stale_match_count?: number;
}

export interface GlobalDiagnosticsResponse {
  provider: string;
  is_configured: boolean;
  connectivity: string;
  scheduler_state: string;
  last_successful_fetch_at: string | null;
  last_attempted_fetch_at: string | null;
  next_scheduled_refresh_at: string | null;
  local_last_live_sync_at?: string | null;
  local_cache_age_seconds?: number | null;
  shared_last_live_sync_at?: string | null;
  shared_last_attempted_fetch_at?: string | null;
  shared_next_scheduled_refresh_at?: string | null;
  standby_last_hydrated_at?: string | null;
  standby_hydration_status?: "not_attempted" | "ok" | "skipped_memory_mode" | "error";
  standby_hydration_error?: string | null;
  current_refresh_interval_seconds: number | null;
  fixture_refresh_interval_seconds: number;
  live_match_count: number;
  stale_match_count: number;
  active_provider_fresh_count?: number;
  active_provider_stale_count?: number;
  active_provider_unknown_count?: number;
  inactive_provider_stale_count?: number;
  inactive_provider_excluded_count?: number;
  cached_match_count: number;
  quarantined_match_count?: number;
  cache_age_seconds: number | null;
  hits_today: number | null;
  hits_limit: number | null;
  hits_remaining: number | null;
  manual_refresh_cooldown_remaining_seconds: number;
  recent_errors: Array<{ at: string; category: string; message: string }>;
  persistence_mode: "database" | "memory";
}

export interface ManualRefreshResponse {
  refreshed: boolean;
  reason: string;
  matches_updated: number;
  hits_today: number | null;
  hits_limit: number | null;
  retry_after_seconds: number | null;
}

export interface GlobalMatchListResponse {
  provider_status: ProviderStatus;
  tournaments: string[];
  total: number;
  page: number;
  page_size: number;
  matches: ExternalMatch[];
}

export interface ExternalBattingEntry {
  player_name: string;
  dismissal: string | null;
  runs: number | null;
  balls: number | null;
  fours: number | null;
  sixes: number | null;
  strike_rate: number | null;
  provider_player_id?: string | null;
}

export interface ExternalBowlingEntry {
  player_name: string;
  overs: string | null;
  maidens: number | null;
  runs: number | null;
  wickets: number | null;
  economy: number | null;
  wides?: number | null;
  no_balls?: number | null;
  provider_player_id?: string | null;
}

export interface ExternalScorecardInnings {
  inning: string;
  batting: ExternalBattingEntry[];
  bowling: ExternalBowlingEntry[];
  extras_total: number | null;
  extras_detail: string | null;
  total_summary: string | null;
  fall_of_wickets: Array<{ label: string }>;
}

export interface UnifiedScorecardResponse {
  source: "simulator" | "provider";
  match_id: string;
  provider: string | null;
  attribution: string | null;
  is_demo: boolean;
  ball_by_ball_available: boolean;
  ball_by_ball: string[];
  partnerships: string[];
  toss_info: string | null;
  result_summary: string | null;
  winner: string | null;
  player_of_the_match?: string | null;
  fetched_at: string | null;
  global_score_fetched_at?: string | null;
  scorecard_behind_live?: boolean;
  scorecard_ahead_of_live?: boolean;
  refresh_scheduled?: boolean;
  next_refresh_at?: string | null;
  innings: ExternalScorecardInnings[];
}

export interface ExternalMatchUpdateItem {
  id: string;
  seq: number | null;
  match_id: string;
  fingerprint: string;
  update_kind: "snapshot" | "innings_change" | "status_change" | "result";
  match_status: ExternalMatchStatus;
  innings_label: string | null;
  score_summary: string | null;
  headline_text: string;
  ai_commentary: string | null;
  ai_model_name: string | null;
  provider_fetch_at: string | null;
  created_at: string;
  is_persisted: boolean;
}

export interface ExternalMatchUpdatesResponse {
  match_id: string;
  source: "persisted_snapshots" | "current_snapshot";
  persistence_ready: boolean;
  is_ball_by_ball: boolean;
  updates: ExternalMatchUpdateItem[];
  note: string | null;
}

export interface SeriesSummary {
  id: string;
  name: string;
  provider: string;
  attribution: string;
  categories: string[];
  formats: string[];
  is_womens: boolean;
  match_count: number;
  live_count: number;
  upcoming_count: number;
  completed_count: number;
  teams: string[];
  venues: string[];
}

export interface SeriesDetail extends SeriesSummary {
  matches: ExternalMatch[];
  points_table_available: boolean;
  points_table_note: string;
  squads_available: boolean;
  squads_note: string;
  news_available: boolean;
  news_note: string;
  statistics: PlatformStatisticsResponse;
}

export interface TeamListItem {
  id: string;
  name: string;
  short_name: string | null;
  logo_url: string | null;
  logo_source?: string | null;
  logo_license_note?: string | null;
  entity_type?: "national_team" | "franchise_team" | "domestic_team" | string;
  country?: string | null;
  competition?: string | null;
  directory_only?: boolean;
  is_womens: boolean;
  categories: string[];
  formats: string[];
  series: string[];
  match_count: number;
  live_count: number;
  upcoming_count: number;
  completed_count: number;
  wins_in_synced: number;
  provider: string;
  attribution: string;
}

export interface TeamProfile extends TeamListItem {
  recent_matches: ExternalMatch[];
  upcoming_matches: ExternalMatch[];
  observed_players: Array<{ id: string; name: string; photo?: PlayerPhotoMeta | null }>;
  stats_scope_note: string;
  rankings_available: boolean;
  rankings_note: string;
}

export interface PlayerPhotoMeta {
  url: string;
  source_name: string;
  source_page_url: string;
  artist: string;
  license_name: string;
  license_url: string | null;
}

export interface PlayerRecord {
  id: string;
  name: string;
  provider: string;
  attribution: string;
  photo?: PlayerPhotoMeta | null;
  matches_in_cache: number;
  innings_batted: number;
  runs: number;
  balls_faced: number;
  fours: number;
  sixes: number;
  highest_score: number;
  strike_rate: number | null;
  wickets: number;
  runs_conceded: number;
  economy: number | null;
  best_bowling: string | null;
  recent_performances: Array<{
    match_id: string;
    inning: string;
    type: "batting" | "bowling";
    summary: string;
  }>;
  scope_note: string;
}

export interface PlatformStatisticsResponse {
  period?: string;
  format?: string;
  attribution?: string;
  cached_scorecards_count: number;
  top_run_scorers: Array<{
    player_id: string;
    player_name: string;
    photo?: PlayerPhotoMeta | null;
    runs: number;
    balls: number;
    innings: number;
    strike_rate: number | null;
  }>;
  top_wicket_takers: Array<{
    player_id: string;
    player_name: string;
    photo?: PlayerPhotoMeta | null;
    wickets: number;
    runs: number;
    innings: number;
  }>;
  highest_scores: Array<{
    player_id: string;
    player_name: string;
    runs: number;
    balls: number;
    strike_rate: number | null;
    match_id: string;
    inning: string;
  }>;
  best_bowling_figures: Array<{
    player_id: string;
    player_name: string;
    wickets: number;
    runs: number;
    overs: string | null;
    economy: number | null;
    match_id: string;
    inning: string;
  }>;
  disclaimer: string;
}

export interface HonestUnavailableResponse {
  available: boolean;
  items: Array<Record<string, unknown>>;
  reason: string;
  attribution: string | null;
}

export interface PlatformCapabilitiesResponse {
  capabilities: Record<string, boolean>;
  providers: Array<{
    id: string;
    display_name: string;
    tier: string;
    attribution: string;
    coverage_note: string;
    quota_note: string;
    capabilities: Record<string, boolean>;
  }>;
  conflicts: Array<Record<string, unknown>>;
  coverage_warning: string;
}

export interface PlatformSearchResponse {
  query: string;
  matches_total: number;
  matches: ExternalMatch[];
  series: SeriesSummary[];
  teams: TeamListItem[];
  players: PlayerRecord[];
  cached_scorecards_count: number;
  attribution: string;
}

export interface AskAiMatchMeta {
  id: string;
  name: string;
  tournament_name?: string | null;
  series_display_label?: string | null;
  match_status: string;
  scheduled_at?: string | null;
  scheduled_has_time?: boolean;
  scheduled_display_ist?: string | null;
  current_score?: string | null;
  source: "provider" | "database";
  scorecard_available?: boolean;
  provider_match_id?: string | null;
  is_stale?: boolean;
  freshness_status?: FreshnessStatus | string;
}

export interface AskAiRetrievalSummary {
  provider_matches_searched?: number;
  db_matches_searched?: number;
  scorecards_checked?: number;
  used_ball_records?: boolean;
  generation_mode?: "gemini_grounded" | "deterministic" | "deterministic_fallback";
}

export interface PlatformAiAskResponse {
  answer: string;
  grounded_records_used: number;
  attribution: string;
  response_status?: "answered" | "ambiguous" | "insufficient_data";
  selected_match?: AskAiMatchMeta | null;
  candidate_matches?: AskAiMatchMeta[];
  supporting_facts?: string[];
  unavailable_details?: string[];
  retrieval_summary?: AskAiRetrievalSummary;
}

export interface OverSummaryPoint {
  over: number;
  runs: number;
  cumulative_runs: number;
  wickets: number;
  cumulative_wickets: number;
  boundaries_fours: number;
  boundaries_sixes: number;
  extras: number;
  run_rate: number;
  required_run_rate: number | null;
}

export interface PhaseBreakdownItem {
  phase: string;
  overs_range: string;
  runs: number;
  wickets: number;
  fours: number;
  sixes: number;
  run_rate: number;
}

export interface WicketTimelineEvent {
  wicket_number: number;
  over_ball: string | null;
  batter: string | null;
  bowler: string | null;
  team_score: string | null;
  dismissal: string | null;
}

export interface PartnershipAnalyticsItem {
  wicket_number: number | null;
  label: string;
  batter_one: string | null;
  batter_two: string | null;
  runs: number | null;
  balls: number | null;
  duration: string | null;
}

export interface BoundaryDistribution {
  dot_balls: number | null;
  singles_twos_threes: number | null;
  fours: number;
  sixes: number;
  extras_balls: number | null;
  fours_runs: number;
  sixes_runs: number;
}

export interface InningsAnalytics {
  innings_number: number;
  label: string;
  batting_team: string;
  total_runs: number | null;
  wickets: number | null;
  overs: string | null;
  run_rate: number | null;
  target_runs: number | null;
  runs_remaining: number | null;
  required_run_rate: number | null;
  is_super_over: boolean;
  overs_summary: OverSummaryPoint[];
  phase_breakdown: PhaseBreakdownItem[];
  wicket_timeline: WicketTimelineEvent[];
  partnerships: PartnershipAnalyticsItem[];
  boundary_distribution: BoundaryDistribution | null;
}

export interface InningsHighlightItem {
  category: string;
  title: string;
  detail: string;
  evidence: string;
}

export interface InningsSummaryResponse {
  id: string;
  match_id: string;
  innings_id: string;
  innings_number: number;
  source_sequence_boundary: number;
  final_score: number;
  final_wickets: number;
  final_overs: string;
  overview_text: string | null;
  highlights: InningsHighlightItem[];
  status: "completed" | "insufficient_data" | "failed";
  model_name: string | null;
  error_category: string | null;
  created_at: string;
  updated_at: string;
}

export interface MatchAnalyticsResponse {
  match_id: string;
  source: "simulator" | "provider";
  match_format: string | null;
  is_demo: boolean;
  has_over_by_over: boolean;
  has_wickets_timeline: boolean;
  has_partnerships: boolean;
  has_boundaries: boolean;
  shot_zone_available: boolean;
  attribution: string | null;
  innings: InningsAnalytics[];
  unavailable_reason: string | null;
}
