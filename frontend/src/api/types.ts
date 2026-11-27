export type UiLoadState =
  | "INITIAL"
  | "LOADING"
  | "SUCCESS"
  | "EMPTY"
  | "ERROR"
  | "RETRY"
  | "PERMISSION_DENIED";

export type PolicyVerdict =
  | "HOLD_COLLECTING_DATA"
  | "HOLD_SRM_ALERT"
  | "HOLD_NOISY_CI"
  | "BREACH_PROPOSED_ROLLBACK"
  | "PROPOSE_PROMOTE";

export type RecommendedAction = "NO_OP" | "ROLLBACK_TO_CONTROL" | "PROMOTE_WINNER";

export interface VariantTelemetryStats {
  variant: string;
  total_requests: number;
  error_count: number;
  error_rate: number;
  p95_latency_ms: number;
  avg_latency_ms: number;
  top_error_types: Record<string, number>;
  share_pct: number;
}

export interface TelemetryBucketPoint {
  bucket_index: number;
  label: string;
  window_start: number;
  window_end: number;
  per_variant_error_rate: Record<string, number>;
  per_variant_requests: Record<string, number>;
  per_variant_p95_ms: Record<string, number>;
}

export interface TelemetrySummary {
  window_seconds: number;
  total_requests: number;
  variants: Record<string, VariantTelemetryStats>;
  breaching_variants: string[];
  breach_reason: string | null;
  chi_squared_p_value: number | null;
  local_srm_detected: boolean;
  buckets: TelemetryBucketPoint[];
}

export interface BayesianVariantStat {
  variant: string;
  exposures: number;
  conversions: number;
  conversion_rate: number;
  lift: number | null;
  ci_low: number | null;
  ci_high: number | null;
  chance_to_win: number | null;
}

export interface BayesianSnapshot {
  available: boolean;
  as_of: string | null;
  experiment_status: string;
  srm_p_value: number | null;
  srm_detected: boolean;
  min_identities_per_arm: number;
  min_conversions_per_arm: number;
  sample_floor_met: boolean;
  winning_variant: string | null;
  win_probability: number | null;
  ci_low: number | null;
  ci_high: number | null;
  variant_stats: Record<string, BayesianVariantStat>;
}

export interface DecisionBrief {
  headline: string;
  explanation: string;
  impact_summary: string;
  recommended_action: RecommendedAction;
  confidence_note: string;
  generated_by: "llm" | "deterministic_template";
}

export interface DecisionRecord {
  id: number;
  experiment_id: number;
  created_at: string;
  updated_at: string;
  state: "PENDING_APPROVAL" | "EXECUTED" | "REJECTED" | "EXECUTION_FAILED" | "SUPERSEDED";
  policy_verdict: PolicyVerdict;
  recommended_action: RecommendedAction;
  brief: DecisionBrief;
  api_diff: {
    steps?: Array<{
      step: number;
      method: string;
      endpoint: string;
      payload: Record<string, unknown>;
    }>;
    expected_outcome?: string;
  };
  approved_by: string | null;
  resolved_at: string | null;
  execution_error: string | null;
}

export interface AuditLogEntry {
  id: number;
  timestamp: string;
  actor: string;
  method: string;
  endpoint: string;
  request_payload: Record<string, unknown> | null;
  http_status: number;
  response_summary: string;
  duration_ms: number;
}

export interface TelemetryEventRow {
  id: number;
  timestamp: string;
  request_id: string;
  user_id: string;
  variant: string;
  http_status: number;
  latency_ms: number;
  error_type: string | null;
  error_detail: string | null;
  flag_source: string;
  source_tag: string;
}

export interface FlagsmithHealth {
  connected: boolean;
  mode: string;
  api_url: string;
  events_url: string;
  refresh_interval_seconds: number;
  local_evaluation: boolean;
  environment_updated_at: string | null;
  exposure_events_sent: number;
  conversion_events_sent: number;
  last_error: string | null;
}

export interface PilotStateResponse {
  generated_at: string;
  extractor_mode: "llm" | "deterministic_structural";
  offline_fallback: boolean;
  flagsmith_health: FlagsmithHealth;
  experiment: {
    id: number;
    name: string;
    feature_name: string;
    status: string;
    hypothesis: string;
    rollout_percentage: number;
    allocations: Record<string, number>;
    rollout_decision: string | null;
    rollout_variant: number | null;
  };
  thresholds: {
    error_rate_max: number;
    min_requests: number;
    latency_p95_max_ms: number;
    min_identities_floor: number;
    min_conversions_floor: number;
    win_prob_min: number;
  };
  telemetry: TelemetrySummary;
  bayesian: BayesianSnapshot;
  evaluation: {
    verdict: PolicyVerdict;
    recommended_action: RecommendedAction;
    reason: string;
    breaching_variant: string | null;
    winning_variant: string | null;
    target_mv_option_id: number | null;
    ci_locked: boolean;
    srm_locked: boolean;
    expected_api_diff?: Record<string, unknown> | null;
  };
  pending_decision: DecisionRecord | null;
  latest_decision: DecisionRecord | null;
  decisions: DecisionRecord[];
  recent_events: TelemetryEventRow[];
  audit_logs: AuditLogEntry[];
}

export interface SandboxCompareResult {
  user_id: string;
  sandbox: boolean;
  outcomes: Record<
    string,
    {
      ok: boolean;
      latency_ms: number;
      extractor_mode: string;
      extraction?: Record<string, unknown>;
      error_type?: string;
      error?: string;
    }
  >;
}
