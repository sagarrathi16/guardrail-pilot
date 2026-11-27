"""DecisionBrief synthesis tests covering both live LLM JSON output and safe fallback."""

from __future__ import annotations

import json

import httpx

from app.adapters.llm_real import RealLLMClient
from app.pilot.briefer import generate_decision_brief
from app.pilot.schemas import (
    BayesianSnapshot,
    PolicyEvaluation,
    PolicyVerdict,
    RecommendedAction,
    TelemetrySummary,
    VariantTelemetryStats,
)


def _sample_eval_and_telemetry():
    tel = TelemetrySummary(
        window_seconds=300,
        total_requests=30,
        variants={
            "variant_b": VariantTelemetryStats(
                variant="variant_b",
                total_requests=25,
                error_count=15,
                error_rate=0.60,
                p95_latency_ms=14.0,
                avg_latency_ms=8.0,
                top_error_types={"JSONDecodeError": 15},
            )
        },
        breaching_variants=["variant_b"],
        breach_reason="variant_b error rate 60.0% exceeds 5.0%",
    )
    ev = PolicyEvaluation(
        verdict=PolicyVerdict.BREACH_PROPOSED_ROLLBACK,
        recommended_action=RecommendedAction.ROLLBACK_TO_CONTROL,
        reason="variant_b error rate 60.0% exceeds 5.0%",
        breaching_variant="variant_b",
        ci_locked=False,
    )
    bay = BayesianSnapshot(available=False, experiment_status="running")
    return ev, tel, bay


async def test_briefer_uses_real_llm_when_key_configured_and_validates_json() -> None:
    ev, tel, bay = _sample_eval_and_telemetry()

    def llm_handler(request: httpx.Request) -> httpx.Response:
        content = json.dumps(
            {
                "headline": "Pause variant_b immediately (60.0% parse failures)",
                "explanation": "15 of 25 requests assigned to variant_b failed with JSONDecodeError.",
                "impact_summary": "Rolling back returns 100% of users to control within 2 seconds.",
                "recommended_action": "ROLLBACK_TO_CONTROL",
                "confidence_note": "Observed over 25 rolling requests.",
            }
        )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": content}}]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(llm_handler)) as http:
        client = RealLLMClient(
            base_url="https://api.openai.com/v1",
            model="gpt-4o-mini",
            api_key="sk-test-valid-key-1234",
            client=http,
        )
        brief = await generate_decision_brief(
            evaluation=ev,
            telemetry=tel,
            bayesian=bay,
            llm_client=client,
        )
    assert brief.generated_by == "llm"
    assert brief.recommended_action == RecommendedAction.ROLLBACK_TO_CONTROL
    assert "60.0%" in brief.headline


async def test_briefer_falls_back_cleanly_when_llm_returns_malformed_json() -> None:
    ev, tel, bay = _sample_eval_and_telemetry()

    def bad_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "not valid json output {{"}}]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(bad_handler)) as http:
        client = RealLLMClient(
            base_url="https://api.openai.com/v1",
            model="gpt-4o-mini",
            api_key="sk-test-valid-key-1234",
            client=http,
        )
        brief = await generate_decision_brief(
            evaluation=ev,
            telemetry=tel,
            bayesian=bay,
            llm_client=client,
        )
    assert brief.generated_by == "deterministic_template"
    assert brief.recommended_action == RecommendedAction.ROLLBACK_TO_CONTROL
    assert "15/25" in brief.explanation
