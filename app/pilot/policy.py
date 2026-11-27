"""Deterministic policy engine enforcing sub-second guardrails, CI-honesty blocking, and HITL diffs."""

from __future__ import annotations

from typing import Any

from app.pilot.schemas import (
    BayesianSnapshot,
    PolicyEvaluation,
    PolicyVerdict,
    RecommendedAction,
    TelemetrySummary,
)


def extract_mv_option_map(experiment: dict[str, Any] | None) -> dict[str, int]:
    """Map multivariate variant keys/values (e.g. 'variant_a') to integer Flagsmith MV option IDs."""
    if not experiment:
        return {}
    opts = ((experiment.get("feature") or {}).get("multivariate_options")) or []
    mapping: dict[str, int] = {}
    for opt in opts:
        opt_id = opt.get("id")
        if opt_id is None:
            continue
        key = str(opt.get("key") or opt.get("string_value") or opt.get("value") or "").strip()
        if key:
            mapping[key] = int(opt_id)
    return mapping


def evaluate_policy(
    *,
    telemetry: TelemetrySummary,
    bayesian: BayesianSnapshot,
    experiment: dict[str, Any] | None,
    env_key: str,
    experiment_id: int,
    min_win_probability: float = 0.95,
    min_identities_floor: int = 50,
    min_conversions_floor: float = 5.0,
) -> PolicyEvaluation:
    """Evaluate telemetry + Flagsmith Bayesian stats strictly preventing unsafe/noisy mutations."""
    exp_status = str((experiment or {}).get("status") or bayesian.experiment_status or "unknown").lower()
    mv_map = extract_mv_option_map(experiment)
    all_mv_ids = list(mv_map.values())

    # If experiment is already PAUSED or COMPLETED, hold quietly with NO_OP (no duplicate triggers)
    if exp_status in ("paused", "completed"):
        return PolicyEvaluation(
            verdict=PolicyVerdict.HOLD_COLLECTING_DATA,
            recommended_action=RecommendedAction.NO_OP,
            reason=f"Experiment is currently {exp_status}; watchdog monitoring passive state.",
            ci_locked=True,
            srm_locked=False,
        )

    # 1. PRIORITY 1: Fast real-time guardrail breach (RT-01 two-step rollback diff)
    if telemetry.breaching_variants:
        primary_bad = telemetry.breaching_variants[0]
        api_diff = {
            "steps": [
                {
                    "step": 1,
                    "method": "POST",
                    "endpoint": f"/api/v1/environments/{env_key}/experiments/{experiment_id}/pause/",
                    "payload": {},
                },
                {
                    "step": 2,
                    "method": "PATCH",
                    "endpoint": f"/api/v1/environments/{env_key}/experiments/{experiment_id}/rollout/",
                    "payload": {
                        "enabled": True,
                        "rollout_percentage": 0.0,
                        "feature_state_value": {"type": "string", "value": "control"},
                        "multivariate_feature_state_values": [
                            {"multivariate_feature_option": oid, "percentage_allocation": 0.0}
                            for oid in all_mv_ids
                        ],
                    },
                },
            ],
            "expected_outcome": "Experiment PAUSED and 100% of identities fall back to validated control.",
        }
        return PolicyEvaluation(
            verdict=PolicyVerdict.BREACH_PROPOSED_ROLLBACK,
            recommended_action=RecommendedAction.ROLLBACK_TO_CONTROL,
            reason=telemetry.breach_reason or f"{primary_bad} breached safety threshold.",
            breaching_variant=primary_bad,
            ci_locked=False,
            srm_locked=False,
            expected_api_diff=api_diff,
        )

    # 2. PRIORITY 2: SRM integrity check (Flagsmith Bayesian srm_p_value < 0.001 OR local Chi-sq < 0.001)
    if bayesian.srm_detected or telemetry.local_srm_detected:
        p_val = bayesian.srm_p_value if bayesian.srm_p_value is not None else telemetry.chi_squared_p_value
        return PolicyEvaluation(
            verdict=PolicyVerdict.HOLD_SRM_ALERT,
            recommended_action=RecommendedAction.NO_OP,
            reason=(
                f"Sample Ratio Mismatch detected (p={p_val}). Traffic split diverges significantly from configured rollout weights; holding promotion."
            ),
            ci_locked=True,
            srm_locked=True,
        )

    # 3. PRIORITY 3: Flagsmith sample-size floor check (>=50 identities/arm AND >=5 conversions/arm)
    if not bayesian.available or not bayesian.sample_floor_met:
        return PolicyEvaluation(
            verdict=PolicyVerdict.HOLD_COLLECTING_DATA,
            recommended_action=RecommendedAction.NO_OP,
            reason=(
                f"Collecting baseline data (min_identities={bayesian.min_identities_per_arm}/{min_identities_floor}, "
                f"min_conversions={int(bayesian.min_conversions_per_arm)}/{int(min_conversions_floor)})."
            ),
            ci_locked=True,
            srm_locked=False,
        )

    # 4. PRIORITY 4: CI-Honesty check (THE KILL-SHOT: CI crossing <= 0 MUST NEVER promote!)
    win_var = bayesian.winning_variant
    win_prob = bayesian.win_probability
    ci_low = bayesian.ci_low
    ci_high = bayesian.ci_high

    if win_var is None or win_prob is None:
        return PolicyEvaluation(
            verdict=PolicyVerdict.HOLD_COLLECTING_DATA,
            recommended_action=RecommendedAction.NO_OP,
            reason="Bayesian inference intervals not yet populated.",
            ci_locked=True,
        )

    # If chance_to_win is below threshold OR the 95% credible interval crosses 0% -> HOLD_NOISY_CI
    if win_prob < min_win_probability or ci_low is None or ci_low <= 0.0:
        ci_text = (
            f"[{ci_low * 100:+.1f}%, {ci_high * 100:+.1f}%]"
            if ci_low is not None and ci_high is not None
            else "unavailable"
        )
        return PolicyEvaluation(
            verdict=PolicyVerdict.HOLD_NOISY_CI,
            recommended_action=RecommendedAction.NO_OP,
            reason=(
                f"Candidate {win_var} shows {win_prob * 100:.1f}% chance_to_win, "
                f"but 95% credible interval {ci_text} crosses 0% or falls below {min_win_probability * 100:.0f}%. Promotion locked."
            ),
            winning_variant=win_var,
            ci_locked=True,
            srm_locked=False,
        )

    # 5. PRIORITY 5: Statistically significant, CI-positive, guardrail-healthy winner -> PROPOSE_PROMOTE
    target_id = mv_map.get(win_var)
    if target_id is None:
        return PolicyEvaluation(
            verdict=PolicyVerdict.HOLD_COLLECTING_DATA,
            recommended_action=RecommendedAction.NO_OP,
            reason=f"Cannot resolve Flagsmith integer mv-option id for winning variant '{win_var}'.",
            winning_variant=win_var,
            ci_locked=True,
        )

    promote_diff = {
        "steps": [
            {
                "step": 1,
                "method": "POST",
                "endpoint": f"/api/v1/environments/{env_key}/experiments/{experiment_id}/complete/",
                "payload": {
                    "rollout_decision": "variant",
                    "rollout_variant": target_id,
                },
            }
        ],
        "expected_outcome": f"Experiment COMPLETED and {win_var} (mv_option_id={target_id}) shipped to 100% of users.",
    }
    return PolicyEvaluation(
        verdict=PolicyVerdict.PROPOSE_PROMOTE,
        recommended_action=RecommendedAction.PROMOTE_WINNER,
        reason=(
            f"{win_var} leads with {win_prob * 100:.1f}% chance_to_win and positive 95% CI "
            f"[{ci_low * 100:+.1f}%, {(ci_high or 0) * 100:+.1f}%] while all guardrails remain healthy."
        ),
        winning_variant=win_var,
        target_mv_option_id=target_id,
        ci_locked=False,
        srm_locked=False,
        expected_api_diff=promote_diff,
    )
