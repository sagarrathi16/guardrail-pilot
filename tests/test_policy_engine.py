"""Policy engine tests covering all 5 states, CI-honesty locking, and integer MV promotion."""

from __future__ import annotations

from app.pilot.policy import evaluate_policy
from app.pilot.schemas import (
    BayesianSnapshot,
    BayesianVariantStat,
    PolicyVerdict,
    RecommendedAction,
    TelemetrySummary,
    VariantTelemetryStats,
)

SAMPLE_EXPERIMENT = {
    "id": 1,
    "status": "running",
    "feature": {
        "id": 1,
        "name": "extraction_pipeline_mode",
        "multivariate_options": [
            {"id": 11, "key": "variant_a"},
            {"id": 12, "key": "variant_b"},
        ],
    },
}


def _healthy_telemetry() -> TelemetrySummary:
    return TelemetrySummary(
        window_seconds=300,
        total_requests=210,
        variants={
            "control": VariantTelemetryStats(
                variant="control", total_requests=70, error_count=1, error_rate=0.014, p95_latency_ms=12.0, avg_latency_ms=8.0, share_pct=33.3
            ),
            "variant_a": VariantTelemetryStats(
                variant="variant_a", total_requests=70, error_count=0, error_rate=0.0, p95_latency_ms=14.0, avg_latency_ms=9.0, share_pct=33.3
            ),
            "variant_b": VariantTelemetryStats(
                variant="variant_b", total_requests=70, error_count=1, error_rate=0.014, p95_latency_ms=10.0, avg_latency_ms=7.0, share_pct=33.3
            ),
        },
        breaching_variants=[],
    )


def test_noisy_ci_crossing_zero_never_promotes_even_at_high_win_probability() -> None:
    """Kill-shot check: 84% (or 91%) chance_to_win with ci_low <= 0 MUST return HOLD_NOISY_CI + NO_OP."""
    bayesian = BayesianSnapshot(
        available=True,
        experiment_status="running",
        srm_p_value=0.88,
        srm_detected=False,
        min_identities_per_arm=70,
        min_conversions_per_arm=68,
        sample_floor_met=True,
        winning_variant="variant_a",
        win_probability=0.84,
        ci_low=-0.02,
        ci_high=0.14,
        variant_stats={
            "variant_a": BayesianVariantStat(
                variant="variant_a",
                exposures=70,
                conversions=69,
                conversion_rate=0.985,
                lift=0.04,
                ci_low=-0.02,
                ci_high=0.14,
                chance_to_win=0.84,
            )
        },
    )
    res = evaluate_policy(
        telemetry=_healthy_telemetry(),
        bayesian=bayesian,
        experiment=SAMPLE_EXPERIMENT,
        env_key="env123",
        experiment_id=1,
    )
    assert res.verdict == PolicyVerdict.HOLD_NOISY_CI
    assert res.recommended_action == RecommendedAction.NO_OP
    assert res.ci_locked is True
    assert res.expected_api_diff is None


def test_96_percent_win_with_zero_crossing_ci_still_locks_promotion() -> None:
    """Even above 95% win_prob, if ci_low <= 0.0, policy locks promotion."""
    bayesian = BayesianSnapshot(
        available=True,
        experiment_status="running",
        srm_p_value=0.88,
        srm_detected=False,
        min_identities_per_arm=80,
        min_conversions_per_arm=75,
        sample_floor_met=True,
        winning_variant="variant_a",
        win_probability=0.96,
        ci_low=0.0,
        ci_high=0.18,
    )
    res = evaluate_policy(
        telemetry=_healthy_telemetry(),
        bayesian=bayesian,
        experiment=SAMPLE_EXPERIMENT,
        env_key="env123",
        experiment_id=1,
    )
    assert res.verdict == PolicyVerdict.HOLD_NOISY_CI
    assert res.recommended_action == RecommendedAction.NO_OP


def test_clean_statistically_significant_winner_proposes_promote_with_integer_id() -> None:
    bayesian = BayesianSnapshot(
        available=True,
        experiment_status="running",
        srm_p_value=0.91,
        srm_detected=False,
        min_identities_per_arm=90,
        min_conversions_per_arm=80,
        sample_floor_met=True,
        winning_variant="variant_a",
        win_probability=0.975,
        ci_low=0.032,
        ci_high=0.194,
    )
    res = evaluate_policy(
        telemetry=_healthy_telemetry(),
        bayesian=bayesian,
        experiment=SAMPLE_EXPERIMENT,
        env_key="env123",
        experiment_id=1,
    )
    assert res.verdict == PolicyVerdict.PROPOSE_PROMOTE
    assert res.recommended_action == RecommendedAction.PROMOTE_WINNER
    assert res.target_mv_option_id == 11
    assert res.expected_api_diff is not None
    assert res.expected_api_diff["steps"][0]["payload"] == {
        "rollout_decision": "variant",
        "rollout_variant": 11,
    }


def test_srm_detected_locks_promotion_even_with_winning_metrics() -> None:
    bayesian = BayesianSnapshot(
        available=True,
        experiment_status="running",
        srm_p_value=0.0001,
        srm_detected=True,
        min_identities_per_arm=90,
        min_conversions_per_arm=80,
        sample_floor_met=True,
        winning_variant="variant_a",
        win_probability=0.99,
        ci_low=0.05,
        ci_high=0.22,
    )
    res = evaluate_policy(
        telemetry=_healthy_telemetry(),
        bayesian=bayesian,
        experiment=SAMPLE_EXPERIMENT,
        env_key="env123",
        experiment_id=1,
    )
    assert res.verdict == PolicyVerdict.HOLD_SRM_ALERT
    assert res.recommended_action == RecommendedAction.NO_OP
    assert res.srm_locked is True


def test_breach_overrides_collecting_data_and_srm_to_protect_production() -> None:
    tel = _healthy_telemetry()
    tel.breaching_variants = ["variant_b"]
    tel.breach_reason = "variant_b error rate 45.0% exceeds 5.0% threshold"

    res = evaluate_policy(
        telemetry=tel,
        bayesian=BayesianSnapshot(available=False, experiment_status="running"),
        experiment=SAMPLE_EXPERIMENT,
        env_key="env123",
        experiment_id=1,
    )
    assert res.verdict == PolicyVerdict.BREACH_PROPOSED_ROLLBACK
    assert res.recommended_action == RecommendedAction.ROLLBACK_TO_CONTROL
    assert res.expected_api_diff is not None
    assert len(res.expected_api_diff["steps"]) == 2
