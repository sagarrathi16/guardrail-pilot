import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { DecisionGateCard } from "./components/DecisionGateCard";
import type { PilotStateResponse } from "./api/types";

function makeBaseState(): PilotStateResponse {
  return {
    generated_at: "2026-11-26T00:00:00Z",
    extractor_mode: "deterministic_structural",
    offline_fallback: false,
    flagsmith_health: {
      connected: true,
      mode: "flagsmith_live",
      api_url: "http://localhost:8000/api/v1/",
      events_url: "http://localhost:8000/api/",
      refresh_interval_seconds: 2,
      local_evaluation: true,
      environment_updated_at: "2026-11-26T00:00:00Z",
      exposure_events_sent: 210,
      conversion_events_sent: 205,
      last_error: null,
    },
    experiment: {
      id: 1,
      name: "Invoice Extractor Repair vs Fast-Parse Rollout",
      feature_name: "extraction_pipeline_mode",
      status: "running",
      hypothesis: "test",
      rollout_percentage: 100,
      allocations: { control: 34, variant_a: 33, variant_b: 33 },
      rollout_decision: null,
      rollout_variant: null,
    },
    thresholds: {
      error_rate_max: 0.05,
      min_requests: 20,
      latency_p95_max_ms: 2500,
      min_identities_floor: 50,
      min_conversions_floor: 5,
      win_prob_min: 0.95,
    },
    telemetry: {
      window_seconds: 300,
      total_requests: 120,
      variants: {},
      breaching_variants: [],
      breach_reason: null,
      chi_squared_p_value: 0.85,
      local_srm_detected: false,
      buckets: [],
    },
    bayesian: {
      available: true,
      as_of: "2026-11-26T00:00:00Z",
      experiment_status: "running",
      srm_p_value: 0.85,
      srm_detected: false,
      min_identities_per_arm: 70,
      min_conversions_per_arm: 65,
      sample_floor_met: true,
      winning_variant: "variant_a",
      win_probability: 0.84,
      ci_low: -0.02,
      ci_high: 0.14,
      variant_stats: {},
    },
    evaluation: {
      verdict: "HOLD_NOISY_CI",
      recommended_action: "NO_OP",
      reason: "95% CI crosses zero [-2.0%, +14.0%]",
      breaching_variant: null,
      winning_variant: "variant_a",
      target_mv_option_id: null,
      ci_locked: true,
      srm_locked: false,
    },
    pending_decision: null,
    latest_decision: null,
    decisions: [],
    recent_events: [],
    audit_logs: [],
  };
}

describe("DecisionGateCard", () => {
  it("keeps promotion button disabled when credible interval crosses 0%", () => {
    render(
      <DecisionGateCard
        data={makeBaseState()}
        busyAction={null}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />
    );
    expect(screen.getByTestId("verdict-pill")).toHaveAttribute("data-verdict", "HOLD_NOISY_CI");
    expect(screen.getByTestId("verdict-pill")).toHaveTextContent(/Locked/i);
    const lockedBtn = screen.getByTestId("btn-promotion-locked");
    expect(lockedBtn).toBeDisabled();
  });

  it("renders interactive Approve Rollback button and collapsed API diff preview on breach", () => {
    const state = makeBaseState();
    state.evaluation.verdict = "BREACH_PROPOSED_ROLLBACK";
    state.evaluation.recommended_action = "ROLLBACK_TO_CONTROL";
    state.pending_decision = {
      id: 7,
      experiment_id: 1,
      created_at: "2026-11-26T00:00:00Z",
      updated_at: "2026-11-26T00:00:00Z",
      state: "PENDING_APPROVAL",
      policy_verdict: "BREACH_PROPOSED_ROLLBACK",
      recommended_action: "ROLLBACK_TO_CONTROL",
      brief: {
        headline: "Guardrail Breach on variant_b",
        explanation: "65% failed validation",
        impact_summary: "Restores 100% control",
        recommended_action: "ROLLBACK_TO_CONTROL",
        confidence_note: "30 samples",
        generated_by: "deterministic_template",
      },
      api_diff: {
        steps: [
          { step: 1, method: "POST", endpoint: "/experiments/1/pause/", payload: {} },
        ],
      },
      approved_by: null,
      resolved_at: null,
      execution_error: null,
    };

    render(
      <DecisionGateCard
        data={state}
        busyAction={null}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />
    );
    const approveBtn = screen.getByTestId("btn-approve-decision");
    expect(approveBtn).toBeEnabled();
    expect(approveBtn).toHaveTextContent("Approve Rollback to Control");
    expect(screen.getByTestId("api-diff-preview")).toHaveTextContent("/experiments/1/pause/");
  });
});
