"""Decision Brief synthesis: real LLM narrative with Pydantic-validated deterministic fallback."""

from __future__ import annotations

import json
import logging

from pydantic import ValidationError

from app.adapters.llm_real import LLMClientError, RealLLMClient
from app.pilot.schemas import (
    BayesianSnapshot,
    DecisionBrief,
    PolicyEvaluation,
    PolicyVerdict,
    TelemetrySummary,
)

logger = logging.getLogger(__name__)


def _deterministic_brief(
    evaluation: PolicyEvaluation,
    telemetry: TelemetrySummary,
    bayesian: BayesianSnapshot,
) -> DecisionBrief:
    """Produce precise, human-readable brief grounded strictly in observed telemetry & stats."""
    if evaluation.verdict == PolicyVerdict.BREACH_PROPOSED_ROLLBACK:
        bad = evaluation.breaching_variant or "treatment"
        stats = telemetry.variants.get(bad)
        err_summary = (
            f"{stats.error_count}/{stats.total_requests} requests ({stats.error_rate * 100:.1f}%) failed"
            if stats
            else evaluation.reason
        )
        top_err = ", ".join(f"{k}={v}" for k, v in (stats.top_error_types if stats else {}).items())
        return DecisionBrief(
            headline=f"Guardrail Breach on {bad}: Pause & Rollback to Control",
            explanation=(
                f"Active treatment variant '{bad}' breached the rolling error/latency guardrail: "
                f"{err_summary}. Top failures: {top_err or 'validation failures'}. "
                "Approving will pause the Flagsmith experiment and set variant allocations to 0%."
            ),
            impact_summary="Redirects 100% of users back to validated control within SDK refresh window.",
            recommended_action=evaluation.recommended_action,
            confidence_note=(
                f"High operational confidence over {stats.total_requests if stats else 0} rolling samples."
            ),
            generated_by="deterministic_template",
        )

    if evaluation.verdict == PolicyVerdict.PROPOSE_PROMOTE:
        win = evaluation.winning_variant or "variant_a"
        win_prob_pct = (bayesian.win_probability or 0.0) * 100.0
        ci_l = (bayesian.ci_low or 0.0) * 100.0
        ci_h = (bayesian.ci_high or 0.0) * 100.0
        return DecisionBrief(
            headline=f"Safe Winner Verified ({win}): Promote to 100% Production",
            explanation=(
                f"Variant '{win}' achieved {win_prob_pct:.1f}% Bayesian chance_to_win with an "
                f"entirely positive 95% credible interval [{ci_l:+.1f}%, {ci_h:+.1f}%] and zero guardrail breaches."
            ),
            impact_summary=f"Completes experiment cleanly and ships {win} (id={evaluation.target_mv_option_id}) to 100%.",
            recommended_action=evaluation.recommended_action,
            confidence_note=f"Sample floor exceeded (min {bayesian.min_identities_per_arm} identities/arm); no SRM detected.",
            generated_by="deterministic_template",
        )

    return DecisionBrief(
        headline=f"Experiment Held ({evaluation.verdict.value})",
        explanation=evaluation.reason,
        impact_summary="No Flagsmith rollout mutation proposed; existing split remains unchanged.",
        recommended_action=evaluation.recommended_action,
        confidence_note="Statistical safety gates keep Flagsmith write actions locked.",
        generated_by="deterministic_template",
    )


async def generate_decision_brief(
    *,
    evaluation: PolicyEvaluation,
    telemetry: TelemetrySummary,
    bayesian: BayesianSnapshot,
    llm_client: RealLLMClient | None = None,
) -> DecisionBrief:
    """Synthesize plain-English DecisionBrief via real LLM if enabled, validated by Pydantic."""
    fallback = _deterministic_brief(evaluation, telemetry, bayesian)
    if llm_client is None or not llm_client.enabled:
        return fallback

    prompt_context = {
        "verdict": evaluation.verdict.value,
        "recommended_action": evaluation.recommended_action.value,
        "reason": evaluation.reason,
        "breaching_variant": evaluation.breaching_variant,
        "winning_variant": evaluation.winning_variant,
        "target_mv_option_id": evaluation.target_mv_option_id,
        "bayesian": {
            "win_probability": bayesian.win_probability,
            "ci_low": bayesian.ci_low,
            "ci_high": bayesian.ci_high,
            "srm_p_value": bayesian.srm_p_value,
            "srm_detected": bayesian.srm_detected,
            "min_identities_per_arm": bayesian.min_identities_per_arm,
        },
        "telemetry": {
            v: {
                "requests": s.total_requests,
                "errors": s.error_count,
                "error_rate": s.error_rate,
                "p95_latency_ms": s.p95_latency_ms,
                "top_error_types": s.top_error_types,
            }
            for v, s in telemetry.variants.items()
        },
    }
    sys_prompt = (
        "You are GuardrailPilot Brief Engine. Summarize experiment health for an engineer approving a "
        "Flagsmith change. Return ONLY valid JSON with keys: headline, explanation, impact_summary, "
        f"recommended_action (must be exact string '{evaluation.recommended_action.value}'), confidence_note. "
        "Cite only exact numbers from the JSON input. Never invent percentages or sample counts."
    )
    try:
        raw = await llm_client.chat_completion(
            system_prompt=sys_prompt,
            user_prompt=json.dumps(prompt_context),
            temperature=0.0,
            max_tokens=700,
        )
        # Strip optional markdown fences before strict Pydantic check
        text = raw.strip()
        if text.startswith("```"):
            start = text.find("{")
            end = text.rfind("}")
            if start != -1 and end != -1:
                text = text[start : end + 1]
        parsed = json.loads(text)
        parsed["recommended_action"] = evaluation.recommended_action.value
        parsed["generated_by"] = "llm"
        return DecisionBrief.model_validate(parsed)
    except (ValidationError, LLMClientError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        logger.warning("LLM briefer failed validation/request; falling back safely: %s", exc)
        return fallback
