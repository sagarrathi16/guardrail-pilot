"""Background 1s Sentinel monitor combining real-time SQLite WAL checks and 305s-guarded Bayesian polling."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any

import httpx

from app.adapters.flagsmith_mgmt_real import FlagsmithMgmtError
from app.adapters.llm_real import RealLLMClient
from app.adapters.ports import FlagsmithControlPort
from app.config import Settings
from app.pilot.briefer import generate_decision_brief
from app.pilot.policy import evaluate_policy
from app.pilot.schemas import (
    BayesianSnapshot,
    PolicyEvaluation,
    RecommendedAction,
    TelemetrySummary,
)
from app.pilot.telemetry import compute_telemetry_summary, parse_flagsmith_bayesian_results
from app.storage.sqlite import SQLiteStore

logger = logging.getLogger(__name__)


def _derive_expected_shares(experiment: dict[str, Any] | None) -> dict[str, float] | None:
    """Derive normalized expected traffic split weights directly from Flagsmith experiment_rollout."""
    if not experiment:
        return {"control": 0.34, "variant_a": 0.33, "variant_b": 0.33}
    rollout = experiment.get("experiment_rollout") or {}
    pct = float(rollout.get("rollout_percentage") or 0.0)
    if pct <= 0.0:
        return None
    mv_options = ((experiment.get("feature") or {}).get("multivariate_options")) or []
    id_to_key = {
        int(opt["id"]): str(opt.get("key") or opt.get("string_value") or f"opt_{opt['id']}")
        for opt in mv_options
        if opt.get("id") is not None
    }
    shares: dict[str, float] = {}
    used = 0.0
    for item in rollout.get("multivariate_feature_state_values") or []:
        opt_id = int(item.get("multivariate_feature_option") or 0)
        alloc = float(item.get("percentage_allocation") or 0.0)
        key = id_to_key.get(opt_id)
        if key and alloc > 0.0:
            shares[key] = alloc / 100.0
            used += alloc
    control_share = max(0.0, 100.0 - used) / 100.0
    if control_share > 0.0:
        shares["control"] = control_share
    return shares or None


class SentinelWorker:
    """Periodic watchdog emitting PENDING_APPROVAL briefs without ever auto-mutating Flagsmith."""

    def __init__(
        self,
        *,
        settings: Settings,
        store: SQLiteStore,
        mgmt: FlagsmithControlPort,
        llm_client: RealLLMClient | None = None,
    ) -> None:
        self._settings = settings
        self._store = store
        self._mgmt = mgmt
        self._llm_client = llm_client
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._tick_lock = asyncio.Lock()

        self.latest_experiment: dict[str, Any] | None = None
        self.latest_telemetry: TelemetrySummary = compute_telemetry_summary(
            [],
            error_rate_max=settings.guardrail_error_rate_max,
            min_requests=settings.guardrail_min_requests,
            latency_p95_max_ms=settings.guardrail_latency_p95_max_ms,
        )
        self.latest_bayesian: BayesianSnapshot = BayesianSnapshot(available=False)
        self.latest_evaluation: PolicyEvaluation | None = None
        self._last_bayesian_poll = 0.0
        self.last_error: str | None = None

    def start(self) -> None:
        """Start background 1s telemetry/policy tick loop."""
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self._loop(), name="guardrailpilot-sentinel")

    async def stop(self) -> None:
        """Gracefully cancel Sentinel background loop."""
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.run_tick()
            except (FlagsmithMgmtError, httpx.HTTPError, ValueError, RuntimeError, OSError, KeyError) as exc:
                self.last_error = str(exc)
                logger.warning("Sentinel tick warning: %s", exc)
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self._settings.sentinel_tick_seconds,
                )
            except TimeoutError:
                pass

    async def poll_bayesian(self, *, trigger_refresh: bool = False) -> BayesianSnapshot:
        """Fetch Flagsmith experiment metadata + Bayesian results, triggering refresh if cooldown allows."""
        env_key = self._settings.flagsmith_env_key
        exp_id = self._settings.flagsmith_experiment_id
        if not env_key:
            return BayesianSnapshot(available=False, experiment_status="unconfigured")

        try:
            exp = await self._mgmt.get_experiment(env_key, exp_id)
            self.latest_experiment = exp
            exp_status = str(exp.get("status") or "unknown").lower()

            if trigger_refresh and exp_status == "running":
                await self._mgmt.refresh_results(env_key, exp_id)

            raw_res = await self._mgmt.get_results(env_key, exp_id)
            parsed = parse_flagsmith_bayesian_results(
                raw_res,
                experiment_status=exp_status,
            )
            if parsed.available:
                self._store.insert_bayesian_snapshot(
                    experiment_id=exp_id,
                    win_probability=parsed.win_probability,
                    ci_low=parsed.ci_low,
                    ci_high=parsed.ci_high,
                    srm_detected=parsed.srm_detected,
                    min_identities_per_arm=parsed.min_identities_per_arm,
                    min_conversions_per_arm=int(parsed.min_conversions_per_arm),
                    variant_stats={
                        k: v.model_dump(mode="json") for k, v in parsed.variant_stats.items()
                    },
                    raw_payload=raw_res,
                )
            self.latest_bayesian = parsed
            self.last_error = None
            return parsed
        except (FlagsmithMgmtError, httpx.HTTPError, ValueError, RuntimeError, OSError, KeyError) as exc:
            self.last_error = str(exc)
            logger.debug("Bayesian poll skipped/failed (%s)", exc)
            return self.latest_bayesian

    async def run_tick(
        self,
        *,
        force_bayesian_fetch: bool = False,
        trigger_refresh: bool = False,
    ) -> PolicyEvaluation:
        """Run one telemetry aggregation, optional Bayesian refresh, policy check, and brief creation."""
        async with self._tick_lock:
            now_mono = time.monotonic()
            if (
                force_bayesian_fetch
                or self.latest_experiment is None
                or (now_mono - self._last_bayesian_poll) >= self._settings.bayesian_poll_seconds
            ):
                self._last_bayesian_poll = now_mono
                await self.poll_bayesian(trigger_refresh=trigger_refresh)

            rows = self._store.fetch_all_telemetry()
            expected_shares = _derive_expected_shares(self.latest_experiment)
            telemetry = compute_telemetry_summary(
                rows,
                window_seconds=300,
                error_rate_max=self._settings.guardrail_error_rate_max,
                min_requests=self._settings.guardrail_min_requests,
                latency_p95_max_ms=self._settings.guardrail_latency_p95_max_ms,
                expected_shares=expected_shares,
            )
            self.latest_telemetry = telemetry

            evaluation = evaluate_policy(
                telemetry=telemetry,
                bayesian=self.latest_bayesian,
                experiment=self.latest_experiment,
                env_key=self._settings.flagsmith_env_key or "unconfigured",
                experiment_id=self._settings.flagsmith_experiment_id,
            )
            self.latest_evaluation = evaluation

            exp_id = self._settings.flagsmith_experiment_id
            exp_status = str((self.latest_experiment or {}).get("status") or "").lower()
            rollout_pct = float(
                ((self.latest_experiment or {}).get("experiment_rollout") or {}).get("rollout_percentage")
                or 0.0
            )
            stale_pending = self._store.get_pending_decision(exp_id)
            if stale_pending is not None and exp_status == "paused" and rollout_pct == 0.0:
                if stale_pending["recommended_action"] == "ROLLBACK_TO_CONTROL":
                    self._store.resolve_decision(
                        stale_pending["id"],
                        new_state="EXECUTED",
                        approved_by=stale_pending.get("approved_by") or "flagsmith_sync",
                        execution_error=None,
                    )
            elif stale_pending is not None and exp_status == "completed":
                self._store.resolve_decision(
                    stale_pending["id"],
                    new_state="SUPERSEDED",
                    approved_by=stale_pending.get("approved_by") or "flagsmith_sync",
                    execution_error=None,
                )

            if evaluation.recommended_action != RecommendedAction.NO_OP:
                latest_dec = self._store.get_latest_decision(exp_id)
                skip_reopen = False
                if (
                    latest_dec is not None
                    and latest_dec["state"] == "REJECTED"
                    and latest_dec["policy_verdict"] == evaluation.verdict.value
                ):
                    # Avoid immediately re-raising an explicitly dismissed verdict unless errors keep climbing
                    prev_total = int(
                        self._store.get_state(f"rejected_total_requests_{latest_dec['id']}", "0")
                        or "0"
                    )
                    if telemetry.total_requests < prev_total + 10:
                        skip_reopen = True

                if not skip_reopen:
                    brief = await generate_decision_brief(
                        evaluation=evaluation,
                        telemetry=telemetry,
                        bayesian=self.latest_bayesian,
                        llm_client=self._llm_client,
                    )
                    self._store.upsert_pending_decision(
                        experiment_id=exp_id,
                        policy_verdict=evaluation.verdict.value,
                        recommended_action=evaluation.recommended_action.value,
                        brief=brief.model_dump(mode="json"),
                        api_diff=evaluation.expected_api_diff or {},
                    )

            return evaluation
