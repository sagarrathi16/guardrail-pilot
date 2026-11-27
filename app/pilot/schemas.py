"""Pydantic contracts for GuardrailPilot metrics, policy verdicts, briefs, and HITL gate."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


class PolicyVerdict(StrEnum):
    """Exact state machine verdicts prioritizing safety and statistical honesty."""

    HOLD_COLLECTING_DATA = "HOLD_COLLECTING_DATA"
    HOLD_SRM_ALERT = "HOLD_SRM_ALERT"
    HOLD_NOISY_CI = "HOLD_NOISY_CI"
    BREACH_PROPOSED_ROLLBACK = "BREACH_PROPOSED_ROLLBACK"
    PROPOSE_PROMOTE = "PROPOSE_PROMOTE"


class RecommendedAction(StrEnum):
    """Permitted advisory actions; NO_OP locks promotion cleanly until safe."""

    NO_OP = "NO_OP"
    ROLLBACK_TO_CONTROL = "ROLLBACK_TO_CONTROL"
    PROMOTE_WINNER = "PROMOTE_WINNER"


class VariantTelemetryStats(BaseModel):
    """Rolling real-time performance & failure statistics for one variant."""

    variant: str
    total_requests: int
    error_count: int
    error_rate: float
    p95_latency_ms: float
    avg_latency_ms: float
    top_error_types: dict[str, int] = Field(default_factory=dict)
    share_pct: float = 0.0


class TelemetryBucketPoint(BaseModel):
    """Chronological window bucket powering LaunchDarkly-inspired threshold time-series chart."""

    bucket_index: int
    label: str
    window_start: float
    window_end: float
    per_variant_error_rate: dict[str, float] = Field(default_factory=dict)
    per_variant_requests: dict[str, int] = Field(default_factory=dict)
    per_variant_p95_ms: dict[str, float] = Field(default_factory=dict)


class TelemetrySummary(BaseModel):
    """Aggregated telemetry snapshot computed over rolling SQLite WAL rows."""

    window_seconds: int
    total_requests: int
    variants: dict[str, VariantTelemetryStats]
    breaching_variants: list[str]
    breach_reason: str | None = None
    chi_squared_p_value: float | None = None
    local_srm_detected: bool = False
    buckets: list[TelemetryBucketPoint] = Field(default_factory=list)


class BayesianVariantStat(BaseModel):
    """Statsig-inspired Flagsmith Bayesian inference stats for one treatment variant."""

    variant: str
    exposures: int
    conversions: float
    conversion_rate: float
    lift: float | None = None
    ci_low: float | None = None
    ci_high: float | None = None
    chance_to_win: float | None = None


class BayesianSnapshot(BaseModel):
    """Normalized Flagsmith Bayesian statistical state respecting strict sample & CI floors."""

    available: bool
    as_of: str | None = None
    experiment_status: str = "unknown"
    srm_p_value: float | None = None
    srm_detected: bool = False
    min_identities_per_arm: int = 0
    min_conversions_per_arm: float = 0.0
    sample_floor_met: bool = False
    winning_variant: str | None = None
    win_probability: float | None = None
    ci_low: float | None = None
    ci_high: float | None = None
    variant_stats: dict[str, BayesianVariantStat] = Field(default_factory=dict)


class DecisionBrief(BaseModel):
    """Plain-English structured summary rendered on the HITL approval gate."""

    headline: str = Field(min_length=4, max_length=220)
    explanation: str = Field(min_length=8, max_length=800)
    impact_summary: str = Field(min_length=4, max_length=400)
    recommended_action: RecommendedAction
    confidence_note: str = Field(min_length=4, max_length=300)
    generated_by: Literal["llm", "deterministic_template"] = "deterministic_template"


class PolicyEvaluation(BaseModel):
    """Result of evaluating rolling telemetry + Flagsmith Bayesian stats."""

    verdict: PolicyVerdict
    recommended_action: RecommendedAction
    reason: str
    breaching_variant: str | None = None
    winning_variant: str | None = None
    target_mv_option_id: int | None = None
    ci_locked: bool = True
    srm_locked: bool = False
    expected_api_diff: dict[str, Any] | None = None
