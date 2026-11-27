"""Real Flagsmith Management REST client with persistent cooldown guard and two-step rollback."""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import httpx

from app.storage.sqlite import SQLiteStore

logger = logging.getLogger(__name__)

_COOLDOWN_STATE_KEY = "last_results_refresh_epoch"


class FlagsmithMgmtError(RuntimeError):
    """Raised on Flagsmith Management REST failure or fail-closed verification error."""

    def __init__(self, message: str, *, status_code: int | None = None, body: Any = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = body


def build_mgmt_auth_header(api_key: str) -> str:
    """Format Flagsmith Management Authorization header supporting Api-Key and Token credentials."""
    cleaned = api_key.strip()
    if cleaned.startswith(("Api-Key ", "Token ", "Bearer ")):
        return cleaned
    if "." in cleaned:
        return f"Api-Key {cleaned}"
    return f"Token {cleaned}"


class RealFlagsmithMgmtClient:
    """Async httpx client implementing FlagsmithControlPort against Flagsmith REST v1."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        store: SQLiteStore,
        refresh_cooldown_seconds: int = 305,
        timeout_seconds: float = 15.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/") + "/"
        self._api_key = api_key.strip()
        self._store = store
        self._cooldown_seconds = refresh_cooldown_seconds
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=self._base_url,
            timeout=httpx.Timeout(timeout_seconds),
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )

    def _headers(self) -> dict[str, str]:
        if not self._api_key:
            raise FlagsmithMgmtError("FLAGSMITH_API_KEY is missing.", status_code=401)
        return {"Authorization": build_mgmt_auth_header(self._api_key)}

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        actor: str = "sentinel",
        record_audit: bool = False,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        rel = path.lstrip("/")
        resp = await self._client.request(
            method=method,
            url=rel,
            json=json_body,
            headers=self._headers(),
        )
        duration_ms = (time.perf_counter() - started) * 1000.0
        try:
            parsed: Any = resp.json() if resp.content else {}
        except ValueError:
            parsed = {"raw_text": resp.text[:400]}

        if record_audit:
            self._store.append_audit_log(
                actor=actor,
                method=method,
                endpoint=f"/{rel}",
                request_payload=json_body,
                http_status=resp.status_code,
                response_summary=json.dumps(parsed)[:800] if parsed else f"HTTP {resp.status_code}",
                duration_ms=duration_ms,
            )

        if resp.status_code >= 400:
            raise FlagsmithMgmtError(
                f"Flagsmith {method} /{rel} failed with HTTP {resp.status_code}: {parsed}",
                status_code=resp.status_code,
                body=parsed,
            )

        if isinstance(parsed, dict):
            return parsed
        return {"data": parsed, "http_status": resp.status_code}

    async def get_experiment(self, env_key: str, experiment_id: int) -> dict[str, Any]:
        """Read current experiment status, rollout percentages, and mv-option metadata."""
        return await self._request(
            "GET",
            f"environments/{env_key}/experiments/{experiment_id}/",
        )

    async def get_results(self, env_key: str, experiment_id: int) -> dict[str, Any]:
        """Read cached/computed Bayesian results JSON (`{"results": ... | null}`)."""
        return await self._request(
            "GET",
            f"environments/{env_key}/experiments/{experiment_id}/results/",
        )

    async def refresh_results(self, env_key: str, experiment_id: int) -> dict[str, Any]:
        """Trigger Flagsmith Bayesian computation respecting persistent 305s rate-limit cooldown."""
        now = time.time()
        last_str = self._store.get_state(_COOLDOWN_STATE_KEY)
        if last_str is not None:
            try:
                elapsed = now - float(last_str)
            except ValueError:
                elapsed = float(self._cooldown_seconds)
            if elapsed < self._cooldown_seconds:
                remaining = int(self._cooldown_seconds - elapsed)
                return {
                    "skipped": True,
                    "reason": "cooldown_active",
                    "retry_after_seconds": max(remaining, 1),
                }

        started = time.perf_counter()
        rel = f"environments/{env_key}/experiments/{experiment_id}/results/refresh/"
        resp = await self._client.post(rel, headers=self._headers())
        duration_ms = (time.perf_counter() - started) * 1000.0
        try:
            body: Any = resp.json() if resp.content else {}
        except ValueError:
            body = {"raw_text": resp.text[:300]}

        self._store.append_audit_log(
            actor="sentinel_poller",
            method="POST",
            endpoint=f"/{rel}",
            request_payload=None,
            http_status=resp.status_code,
            response_summary=json.dumps(body)[:500] if body else f"HTTP {resp.status_code}",
            duration_ms=duration_ms,
        )

        # Trap #4: Flagsmith enforces a 5-min refresh interval; persist timestamp on 202 or 400 cooldown
        if resp.status_code in (200, 202):
            self._store.set_state(_COOLDOWN_STATE_KEY, str(now))
            return {"status": "accepted", "http_status": resp.status_code, "skipped": False}
        if resp.status_code == 400 and (
            "wait" in str(body).lower()
            or "interval" in str(body).lower()
            or "minute" in str(body).lower()
            or "refresh" in str(body).lower()
        ):
            self._store.set_state(_COOLDOWN_STATE_KEY, str(now))
            return {
                "skipped": True,
                "reason": "flagsmith_rate_limited",
                "http_status": 400,
                "detail": body,
            }

        raise FlagsmithMgmtError(
            f"Flagsmith POST /{rel} failed with HTTP {resp.status_code}: {body}",
            status_code=resp.status_code,
            body=body,
        )

    async def get_exposures(self, env_key: str, experiment_id: int) -> dict[str, Any]:
        """Read Flagsmith exposure diagnostics."""
        return await self._request(
            "GET",
            f"environments/{env_key}/experiments/{experiment_id}/exposures/",
        )

    async def pause_and_rollback(
        self,
        env_key: str,
        experiment_id: int,
        *,
        mv_option_ids: list[int],
        actor: str = "human_approved_executor",
    ) -> dict[str, Any]:
        """Execute RT-01 idempotent two-step rollback (`pause/` + `PATCH .../rollout/` to 100% control) + verify."""
        current = await self.get_experiment(env_key, experiment_id)
        cur_status = str(current.get("status") or "").lower()
        if cur_status == "completed":
            raise FlagsmithMgmtError(
                "Experiment is already completed in Flagsmith and cannot be paused; use Reset & Re-arm to start a fresh experiment.",
                status_code=409,
                body=current,
            )

        resolved_ids = list(mv_option_ids)
        if not resolved_ids:
            opts = ((current.get("feature") or {}).get("multivariate_options")) or []
            resolved_ids = [int(opt["id"]) for opt in opts if opt.get("id") is not None]

        # Step 1: Pause experiment evaluation only if not already paused (idempotent recovery)
        if cur_status != "paused":
            await self._request(
                "POST",
                f"environments/{env_key}/experiments/{experiment_id}/pause/",
                actor=actor,
                record_audit=True,
            )

        # Step 2 (RT-01 critical): Reset rollout percentage & MV weights to 0% -> 100% control
        rollout_payload: dict[str, Any] = {
            "enabled": True,
            "rollout_percentage": 0.0,
            "feature_state_value": {"type": "string", "value": "control"},
            "multivariate_feature_state_values": [
                {"multivariate_feature_option": opt_id, "percentage_allocation": 0.0}
                for opt_id in resolved_ids
            ],
        }
        updated = await self._request(
            "PATCH",
            f"environments/{env_key}/experiments/{experiment_id}/rollout/",
            json_body=rollout_payload,
            actor=actor,
            record_audit=True,
        )

        # Step 3: Re-read experiment state to verify rollback actually landed
        verified = await self.get_experiment(env_key, experiment_id)
        verified_status = str(verified.get("status") or "").lower()
        if verified_status != "paused":
            raise FlagsmithMgmtError(
                f"Fail-closed verification error: expected paused, got {verified.get('status')}",
                status_code=500,
                body=verified,
            )

        return {
            "paused": True,
            "rolled_back": True,
            "status": verified.get("status"),
            "rollout_payload": rollout_payload,
            "experiment": verified if verified else updated,
        }

    async def complete_experiment(
        self,
        env_key: str,
        experiment_id: int,
        *,
        rollout_decision: str,
        rollout_variant_id: int | None = None,
        actor: str = "human_approved_executor",
    ) -> dict[str, Any]:
        """Execute `POST .../complete/` respecting FRT-01 (`rollout_variant` integer ID)."""
        payload: dict[str, Any] = {"rollout_decision": rollout_decision}
        if rollout_decision == "variant":
            if rollout_variant_id is None:
                raise FlagsmithMgmtError(
                    "rollout_variant_id integer is required when rollout_decision='variant'",
                    status_code=400,
                )
            payload["rollout_variant"] = int(rollout_variant_id)

        completed = await self._request(
            "POST",
            f"environments/{env_key}/experiments/{experiment_id}/complete/",
            json_body=payload,
            actor=actor,
            record_audit=True,
        )
        verified = await self.get_experiment(env_key, experiment_id)
        return {
            "completed": str(verified.get("status") or "").lower() == "completed",
            "status": verified.get("status"),
            "rollout_decision": verified.get("rollout_decision"),
            "rollout_variant": verified.get("rollout_variant"),
            "experiment": verified if verified else completed,
        }

    async def aclose(self) -> None:
        """Close the owned async HTTP transport."""
        if self._owns_client:
            await self._client.aclose()
