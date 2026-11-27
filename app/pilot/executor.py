"""Human-in-the-Loop Execution Gate: sole owner of Flagsmith experiment write mutations."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from app.adapters.flagsmith_mgmt_real import FlagsmithMgmtError
from app.adapters.ports import FlagsmithControlPort
from app.config import Settings
from app.pilot.policy import extract_mv_option_map
from app.pilot.sentinel import SentinelWorker
from app.storage.sqlite import SQLiteStore

logger = logging.getLogger(__name__)


class DecisionGateError(RuntimeError):
    """Raised on invalid state transitions or fail-closed Flagsmith write errors."""

    def __init__(self, message: str, *, status_code: int = 409) -> None:
        super().__init__(message)
        self.status_code = status_code


class HumanDecisionExecutor:
    """Executes pending Flagsmith mutations strictly upon explicit human POST approval."""

    def __init__(
        self,
        *,
        settings: Settings,
        store: SQLiteStore,
        mgmt: FlagsmithControlPort,
        sentinel: SentinelWorker,
    ) -> None:
        self._settings = settings
        self._store = store
        self._mgmt = mgmt
        self._sentinel = sentinel

    async def approve(self, *, decision_id: int, approved_by: str = "operator_ui") -> dict[str, Any]:
        """Validate pending decision, execute Flagsmith write(s) + verify, or fail-closed."""
        dec = self._store.get_decision(decision_id)
        if dec is None:
            raise DecisionGateError(f"Decision {decision_id} not found.", status_code=404)
        if dec["state"] not in ("PENDING_APPROVAL", "EXECUTION_FAILED"):
            raise DecisionGateError(
                f"Decision {decision_id} cannot be approved in state '{dec['state']}'.",
                status_code=409,
            )

        action = str(dec["recommended_action"])
        env_key = self._settings.flagsmith_env_key
        exp_id = int(dec["experiment_id"])
        if not env_key:
            raise DecisionGateError("FLAGSMITH_ENV_KEY is not configured.", status_code=500)

        try:
            if action == "ROLLBACK_TO_CONTROL":
                exp = await self._mgmt.get_experiment(env_key, exp_id)
                mv_ids = list(extract_mv_option_map(exp).values())
                mutation_result = await self._mgmt.pause_and_rollback(
                    env_key,
                    exp_id,
                    mv_option_ids=mv_ids,
                    actor=approved_by,
                )
            elif action == "PROMOTE_WINNER":
                steps = (dec.get("api_diff") or {}).get("steps") or []
                rollout_variant_id: int | None = None
                if steps:
                    payload = steps[0].get("payload") or {}
                    if payload.get("rollout_variant") is not None:
                        rollout_variant_id = int(payload["rollout_variant"])
                if rollout_variant_id is None:
                    raise DecisionGateError(
                        "Cannot promote winner without integer rollout_variant id.",
                        status_code=400,
                    )
                mutation_result = await self._mgmt.complete_experiment(
                    env_key,
                    exp_id,
                    rollout_decision="variant",
                    rollout_variant_id=rollout_variant_id,
                    actor=approved_by,
                )
            else:
                raise DecisionGateError(
                    f"Action '{action}' is locked (NO_OP) and cannot mutate Flagsmith.",
                    status_code=409,
                )
        except DecisionGateError:
            raise
        except (FlagsmithMgmtError, httpx.HTTPError, ValueError, RuntimeError, OSError, KeyError) as exc:
            err_msg = str(exc)[:300]
            logger.error("Flagsmith execution failed cleanly (fail-closed): %s", err_msg)
            self._store.resolve_decision(
                decision_id,
                new_state="EXECUTION_FAILED",
                approved_by=approved_by,
                execution_error=err_msg,
            )
            raise DecisionGateError(
                f"Flagsmith mutation failed cleanly (state kept pending retry): {err_msg}",
                status_code=502,
            ) from exc

        executed = self._store.resolve_decision(
            decision_id,
            new_state="EXECUTED",
            approved_by=approved_by,
            execution_error=None,
        )
        if isinstance(mutation_result, dict) and mutation_result.get("experiment"):
            self._sentinel.latest_experiment = mutation_result["experiment"]
        await self._sentinel.run_tick(force_bayesian_fetch=True)

        return {
            "decision": executed,
            "flagsmith_result": mutation_result,
        }

    async def reject(
        self,
        *,
        decision_id: int,
        approved_by: str = "operator_ui",
        reason: str | None = None,
    ) -> dict[str, Any]:
        """Reject pending recommendation without calling any Flagsmith mutation endpoint."""
        dec = self._store.get_decision(decision_id)
        if dec is None:
            raise DecisionGateError(f"Decision {decision_id} not found.", status_code=404)
        if dec["state"] not in ("PENDING_APPROVAL", "EXECUTION_FAILED"):
            raise DecisionGateError(
                f"Decision {decision_id} cannot be rejected in state '{dec['state']}'.",
                status_code=409,
            )

        rejected = self._store.resolve_decision(
            decision_id,
            new_state="REJECTED",
            approved_by=approved_by,
            execution_error=(reason[:300] if reason else "Dismissed by operator"),
        )
        self._store.set_state(
            f"rejected_total_requests_{decision_id}",
            str(self._sentinel.latest_telemetry.total_requests),
        )
        self._store.append_audit_log(
            actor=approved_by,
            method="LOCAL",
            endpoint=f"/api/pilot/decisions/{decision_id}/reject",
            request_payload={"reason": reason} if reason else None,
            http_status=200,
            response_summary="Decision rejected by operator; zero Flagsmith mutations called.",
            duration_ms=0.0,
        )
        return {"decision": rejected}
