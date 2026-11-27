"""FastAPI router for GuardrailPilot control plane, HITL gate, telemetry ingest, and corpus runs."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.pilot.executor import DecisionGateError
from app.pilot.schemas import PolicyVerdict, RecommendedAction
from scripts.corpus_runner import run_corpus

router = APIRouter(prefix="/api", tags=["pilot"])


class DecisionActionRequest(BaseModel):
    """Payload submitted when an operator approves or rejects a proposed Flagsmith mutation."""

    approved_by: str = Field(default="operator_ui", min_length=1, max_length=80)
    reason: str | None = Field(default=None, max_length=300)


class CorpusRunRequest(BaseModel):
    """Request to run genuine invoice workload through /api/target/extract."""

    phase: Literal["baseline", "stress"] = "baseline"
    count: int | None = Field(default=None, ge=1, le=500)


class ResetRequest(BaseModel):
    """Stage reset options; optional re-arm restores live Flagsmith experiment to active 34/33/33 split."""

    rearm_flagsmith: bool = False


class TelemetryIngestRequest(BaseModel):
    """Webhook endpoint allowing external target microservices to push real telemetry into GuardrailPilot."""

    request_id: str = Field(min_length=1, max_length=128)
    user_id: str = Field(min_length=1, max_length=128)
    variant: str = Field(min_length=1, max_length=64)
    http_status: int = Field(ge=100, le=599)
    latency_ms: float = Field(ge=0.0)
    error_type: str | None = Field(default=None, max_length=64)
    error_detail: str | None = Field(default=None, max_length=300)
    flag_source: str = Field(default="external_sdk", max_length=64)


@router.get("/health")
async def health_check(request: Request) -> dict[str, Any]:
    """Liveness and Delete-Test diagnostic report."""
    settings = request.app.state.settings
    evaluator = request.app.state.flag_evaluator
    sentinel = request.app.state.sentinel
    return {
        "status": "ok",
        "extractor_mode": settings.extractor_mode,
        "offline_fallback": settings.pilot_offline_fallback,
        "flagsmith": evaluator.health_status(),
        "sentinel_error": sentinel.last_error,
    }


@router.get("/pilot/state")
async def get_pilot_state(request: Request) -> dict[str, Any]:
    """Return full real-time state snapshot for Mission Control UI."""
    settings = request.app.state.settings
    store = request.app.state.store
    evaluator = request.app.state.flag_evaluator
    sentinel = request.app.state.sentinel

    if sentinel.latest_evaluation is None:
        await sentinel.run_tick(force_bayesian_fetch=True)

    exp_id = settings.flagsmith_experiment_id
    pending = store.get_pending_decision(exp_id)
    latest_dec = store.get_latest_decision(exp_id)
    decisions = store.list_decisions(limit=20)
    recent_events = store.fetch_recent_telemetry(limit=30)
    audit_logs = store.fetch_audit_logs(limit=30)

    exp_raw = sentinel.latest_experiment or {}
    mv_options = ((exp_raw.get("feature") or {}).get("multivariate_options")) or []
    rollout = exp_raw.get("experiment_rollout") or {}
    alloc_map: dict[str, float] = {}
    used = 0.0
    id_to_key = {
        int(o["id"]): str(o.get("key") or o.get("string_value") or o["id"])
        for o in mv_options
        if o.get("id") is not None
    }
    for item in rollout.get("multivariate_feature_state_values") or []:
        key = id_to_key.get(int(item.get("multivariate_feature_option") or 0))
        if key:
            pct = float(item.get("percentage_allocation") or 0.0)
            alloc_map[key] = pct
            used += pct
    if exp_raw:
        alloc_map["control"] = round(max(0.0, 100.0 - used), 2)

    evaluation = sentinel.latest_evaluation
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "extractor_mode": settings.extractor_mode,
        "offline_fallback": settings.pilot_offline_fallback,
        "flagsmith_health": evaluator.health_status(),
        "experiment": {
            "id": exp_id,
            "name": exp_raw.get("name") or settings.flagsmith_feature_name,
            "feature_name": settings.flagsmith_feature_name,
            "status": str(exp_raw.get("status") or "unknown").lower(),
            "hypothesis": exp_raw.get("hypothesis") or "",
            "rollout_percentage": float(rollout.get("rollout_percentage") or 0.0),
            "allocations": alloc_map,
            "rollout_decision": exp_raw.get("rollout_decision"),
            "rollout_variant": exp_raw.get("rollout_variant"),
        },
        "thresholds": {
            "error_rate_max": settings.guardrail_error_rate_max,
            "min_requests": settings.guardrail_min_requests,
            "latency_p95_max_ms": settings.guardrail_latency_p95_max_ms,
            "min_identities_floor": 50,
            "min_conversions_floor": 5,
            "win_prob_min": 0.95,
        },
        "telemetry": sentinel.latest_telemetry.model_dump(mode="json"),
        "bayesian": sentinel.latest_bayesian.model_dump(mode="json"),
        "evaluation": (
            evaluation.model_dump(mode="json")
            if evaluation is not None
            else {
                "verdict": PolicyVerdict.HOLD_COLLECTING_DATA.value,
                "recommended_action": RecommendedAction.NO_OP.value,
                "reason": "Initializing sentinel telemetry.",
                "ci_locked": True,
                "srm_locked": False,
            }
        ),
        "pending_decision": pending,
        "latest_decision": latest_dec,
        "decisions": decisions,
        "recent_events": recent_events,
        "audit_logs": audit_logs,
    }


@router.post("/pilot/evaluate")
async def trigger_evaluation(
    request: Request,
    refresh_bayesian: bool = False,
) -> dict[str, Any]:
    """Force immediate Sentinel evaluation cycle + optional rate-limited Flagsmith refresh."""
    sentinel = request.app.state.sentinel
    evaluation = await sentinel.run_tick(
        force_bayesian_fetch=True,
        trigger_refresh=refresh_bayesian,
    )
    pending = request.app.state.store.get_pending_decision(
        request.app.state.settings.flagsmith_experiment_id
    )
    return {
        "evaluation": evaluation.model_dump(mode="json"),
        "pending_decision": pending,
    }


@router.post("/pilot/decisions/{decision_id}/approve")
async def approve_decision(
    decision_id: int,
    payload: DecisionActionRequest,
    request: Request,
) -> dict[str, Any]:
    """Human approval endpoint triggering verified Flagsmith mutation."""
    executor = request.app.state.executor
    try:
        return await executor.approve(
            decision_id=decision_id,
            approved_by=payload.approved_by,
        )
    except DecisionGateError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.post("/pilot/decisions/{decision_id}/reject")
async def reject_decision(
    decision_id: int,
    payload: DecisionActionRequest,
    request: Request,
) -> dict[str, Any]:
    """Human rejection endpoint clearing pending prompt without touching Flagsmith."""
    executor = request.app.state.executor
    try:
        return await executor.reject(
            decision_id=decision_id,
            approved_by=payload.approved_by,
            reason=payload.reason,
        )
    except DecisionGateError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.get("/pilot/decisions")
async def list_decisions(request: Request) -> dict[str, Any]:
    """List decision lifecycle records newest first."""
    return {"decisions": request.app.state.store.list_decisions(limit=30)}


@router.get("/pilot/audit-log")
async def get_audit_log(request: Request) -> dict[str, Any]:
    """Return immutable Flagsmith API audit log."""
    return {"audit_logs": request.app.state.store.fetch_audit_logs(limit=50)}


@router.post("/telemetry/ingest")
async def ingest_external_telemetry(
    payload: TelemetryIngestRequest,
    request: Request,
) -> dict[str, Any]:
    """Ingest real telemetry webhook event from an external Flagsmith-wrapped service."""
    store = request.app.state.store
    sentinel = request.app.state.sentinel
    store.insert_telemetry(
        request_id=payload.request_id,
        user_id=payload.user_id,
        variant=payload.variant,
        http_status=payload.http_status,
        latency_ms=payload.latency_ms,
        error_type=payload.error_type,
        error_detail=payload.error_detail,
        flag_source=payload.flag_source,
        source_tag="external_ingest",
    )
    evaluation = await sentinel.run_tick()
    return {
        "recorded": True,
        "evaluation": evaluation.model_dump(mode="json"),
    }


@router.post("/pilot/corpus-run")
async def trigger_corpus_run(
    payload: CorpusRunRequest,
    request: Request,
) -> dict[str, Any]:
    """Drive real HTTP invoice traffic through /api/target/extract using internal ASGI transport."""
    transport = httpx.ASGITransport(app=request.app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://guardrailpilot.internal",
        timeout=httpx.Timeout(30.0),
    ) as client:
        summary = await run_corpus(
            client=client,
            phase=payload.phase,
            count=payload.count,
        )
    await asyncio.to_thread(request.app.state.flag_evaluator.flush_events)
    sentinel = request.app.state.sentinel
    evaluation = await sentinel.run_tick(force_bayesian_fetch=True, trigger_refresh=True)
    return {
        "corpus": summary,
        "evaluation": evaluation.model_dump(mode="json"),
    }


@router.post("/pilot/reset")
async def reset_stage_state(
    payload: ResetRequest,
    request: Request,
) -> dict[str, Any]:
    """Clear telemetry/decisions cleanly; optionally re-arm Flagsmith experiment for next demo take."""
    store = request.app.state.store
    settings = request.app.state.settings
    sentinel = request.app.state.sentinel
    mgmt = request.app.state.mgmt

    store.reset_telemetry_and_decisions()
    rearmed = False
    if payload.rearm_flagsmith and settings.flagsmith_env_key:
        env_key = settings.flagsmith_env_key
        exp_id = settings.flagsmith_experiment_id
        # Offline mirror or live Flagsmith re-arm (start + restore 33/33 MV weights)
        if settings.pilot_offline_fallback:
            mgmt.is_rolled_back = False  # type: ignore[attr-defined]
            mgmt.completed_variant_key = None  # type: ignore[attr-defined]
            exp = await mgmt.get_experiment(env_key, exp_id)
            exp_mv = [
                {"multivariate_feature_option": o["id"], "percentage_allocation": 33.0}
                for o in ((exp.get("feature") or {}).get("multivariate_options") or [])
            ]
            mgmt._experiment["status"] = "running"  # type: ignore[attr-defined]
            mgmt._experiment["rollout_decision"] = None  # type: ignore[attr-defined]
            mgmt._experiment["rollout_variant"] = None  # type: ignore[attr-defined]
            mgmt._experiment["experiment_rollout"] = {  # type: ignore[attr-defined]
                "enabled": True,
                "rollout_percentage": 100.0,
                "feature_state_value": {"type": "string", "value": "control"},
                "multivariate_feature_state_values": exp_mv,
                "audience": {"match": "any", "segments": []},
            }
            rearmed = True
        else:
            exp = await mgmt.get_experiment(env_key, exp_id)
            mv_ids = [
                int(o["id"])
                for o in ((exp.get("feature") or {}).get("multivariate_options") or [])
                if o.get("id") is not None
            ]
            # Always restore base environment featurestate back to 100% control (0% MV)
            # so any prior completed winner never hijacks paused/fallback traffic
            fs_list = await mgmt._request(  # type: ignore[attr-defined]
                "GET",
                f"environments/{env_key}/featurestates/",
                actor="stage_reset",
            )
            base_fs = next(
                (f for f in (fs_list.get("results") or []) if f.get("feature_segment") is None),
                None,
            )
            if base_fs is not None:
                mv_zero = [
                    {
                        "id": item["id"],
                        "multivariate_feature_option": item["multivariate_feature_option"],
                        "percentage_allocation": 0.0,
                    }
                    for item in (base_fs.get("multivariate_feature_state_values") or [])
                ]
                await mgmt._request(  # type: ignore[attr-defined]
                    "PATCH",
                    f"environments/{env_key}/featurestates/{base_fs['id']}/",
                    json_body={
                        "enabled": True,
                        "feature_state_value": "control",
                        "multivariate_feature_state_values": mv_zero,
                    },
                    actor="stage_reset",
                    record_audit=True,
                )

            status_val = str(exp.get("status") or "").lower()
            if status_val == "completed":
                feature_id = int((exp.get("feature") or {}).get("id") or 1)
                metric_items = [
                    {
                        "metric": int(m["metric"]),
                        "expected_direction": str(m.get("expected_direction") or "increase"),
                    }
                    for m in (exp.get("metrics") or [])
                    if m.get("metric") is not None
                ]
                created_exp = await mgmt._request(  # type: ignore[attr-defined]
                    "POST",
                    f"environments/{env_key}/experiments/",
                    json_body={
                        "feature": feature_id,
                        "name": str(exp.get("name") or "Invoice Extractor Repair vs Fast-Parse Rollout"),
                        "hypothesis": str(exp.get("hypothesis") or ""),
                        "metrics": metric_items,
                        "experiment_rollout": {
                            "enabled": True,
                            "rollout_percentage": 100.0,
                            "feature_state_value": {"type": "string", "value": "control"},
                            "multivariate_feature_state_values": [
                                {"multivariate_feature_option": mid, "percentage_allocation": 33.0}
                                for mid in mv_ids
                            ],
                        },
                    },
                    actor="stage_reset",
                    record_audit=True,
                )
                new_exp_id = int(created_exp["id"])
                await mgmt._request(  # type: ignore[attr-defined]
                    "POST",
                    f"environments/{env_key}/experiments/{new_exp_id}/start/",
                    actor="stage_reset",
                    record_audit=True,
                )
                settings.flagsmith_experiment_id = new_exp_id
                env_path = Path(".env")
                if env_path.exists():
                    lines = env_path.read_text(encoding="utf-8").splitlines()
                    updated_lines = [
                        f"FLAGSMITH_EXPERIMENT_ID={new_exp_id}"
                        if line.startswith("FLAGSMITH_EXPERIMENT_ID=")
                        else line
                        for line in lines
                    ]
                    env_path.write_text("\n".join(updated_lines) + "\n", encoding="utf-8")
                rearmed = True
            else:
                if status_val == "paused":
                    await mgmt._request(  # type: ignore[attr-defined]
                        "POST",
                        f"environments/{env_key}/experiments/{exp_id}/start/",
                        actor="stage_reset",
                        record_audit=True,
                    )
                if status_val in ("running", "paused"):
                    await mgmt._request(  # type: ignore[attr-defined]
                        "PATCH",
                        f"environments/{env_key}/experiments/{exp_id}/rollout/",
                        json_body={
                            "enabled": True,
                            "rollout_percentage": 100.0,
                            "feature_state_value": {"type": "string", "value": "control"},
                            "multivariate_feature_state_values": [
                                {"multivariate_feature_option": mid, "percentage_allocation": 33.0}
                                for mid in mv_ids
                            ],
                        },
                        actor="stage_reset",
                        record_audit=True,
                    )
                    rearmed = True

    sentinel.latest_experiment = None
    await sentinel.run_tick(force_bayesian_fetch=True)
    return {
        "reset": True,
        "rearmed_flagsmith": rearmed,
        "experiment_status": (sentinel.latest_experiment or {}).get("status"),
    }
