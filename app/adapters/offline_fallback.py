"""Explicit offline fallback adapters enabled ONLY via --offline-fallback or PILOT_OFFLINE_FALLBACK=true."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from flagsmith import Flagsmith
from flagsmith.models import Flag
from flagsmith.offline_handlers import LocalFileHandler

from app.adapters.ports import FlagDecision


class OfflineFlagEvaluator:
    """Evaluates Flagsmith feature flags strictly from an exported local environment document."""

    def __init__(
        self,
        *,
        offline_doc_path: str,
        control_state: OfflineFlagsmithControl | None = None,
    ) -> None:
        self._doc_path = Path(offline_doc_path)
        self._control_state = control_state
        self._exposures = 0
        self._events = 0
        self._handler = LocalFileHandler(str(self._doc_path))
        self._client = Flagsmith(offline_mode=True, offline_handler=self._handler)

    def get_experiment_flag(self, feature_name: str, user_id: str) -> FlagDecision:
        """Evaluate feature deterministically from local environment doc; mirrors paused control rollout."""
        if self._control_state is not None and self._control_state.is_rolled_back:
            return FlagDecision(
                enabled=True,
                variant="control",
                value="control",
                in_experiment=False,
                source="flagsmith_offline_doc",
            )
        if self._control_state is not None and self._control_state.completed_variant_key:
            key = self._control_state.completed_variant_key
            return FlagDecision(
                enabled=True,
                variant=key,
                value=key,
                in_experiment=False,
                source="flagsmith_offline_doc",
            )

        flag = self._client.get_identity_flags(identifier=user_id).get_flag(feature_name)
        if isinstance(flag, Flag):
            in_exp = bool(flag.experiment and flag.experiment.in_experiment)
            variant = flag.variant or (
                str(flag.value) if flag.value else ("control" if flag.enabled else "off")
            )
            if in_exp:
                self._exposures += 1
            return FlagDecision(
                enabled=bool(flag.enabled),
                variant=variant,
                value=flag.value,
                in_experiment=in_exp,
                source="flagsmith_offline_doc",
            )
        return FlagDecision(
            enabled=True,
            variant="control",
            value="control",
            in_experiment=False,
            source="flagsmith_offline_doc",
        )

    def track_event(self, event_name: str, user_id: str, value: float | None = None) -> None:
        """Record offline event count locally without claiming Flagsmith warehouse ingestion."""
        self._events += 1

    def health_status(self) -> dict[str, Any]:
        """Clearly announce offline fallback mode so Delete Test never misleads."""
        return {
            "connected": False,
            "mode": "flagsmith_offline_doc",
            "api_url": f"file://{self._doc_path}",
            "events_url": "offline://disabled",
            "refresh_interval_seconds": 0,
            "local_evaluation": True,
            "environment_updated_at": None,
            "exposure_events_sent": self._exposures,
            "conversion_events_sent": self._events,
            "last_error": "Offline fallback explicitly enabled (--offline-fallback).",
        }

    def flush_events(self) -> None:
        """No network queue to flush in offline fallback mode."""

    def flush_and_close(self) -> None:
        """No background network threads to flush in offline mode."""


class OfflineFlagsmithControl:
    """In-memory Management REST mirror backed by local JSON fixtures for --offline-fallback."""

    def __init__(
        self,
        *,
        results_fixture_path: str = "./fixtures/offline_bayesian_results.json",
    ) -> None:
        self._results_path = Path(results_fixture_path)
        self._mv_options = [
            {
                "id": 1,
                "type": "unicode",
                "string_value": "variant_a",
                "default_percentage_allocation": 0.0,
                "key": "variant_a",
            },
            {
                "id": 2,
                "type": "unicode",
                "string_value": "variant_b",
                "default_percentage_allocation": 0.0,
                "key": "variant_b",
            },
        ]
        self._experiment: dict[str, Any] = {
            "id": 1,
            "name": "Invoice Extractor Repair vs Fast-Parse Rollout",
            "hypothesis": "Variant A (repair) sustains valid extraction while Variant B (unvalidated) fails on noisy inputs.",
            "status": "running",
            "rollout_decision": None,
            "rollout_variant": None,
            "feature": {
                "id": 1,
                "name": "extraction_pipeline_mode",
                "type": "MULTIVARIATE",
                "initial_value": "control",
                "multivariate_options": self._mv_options,
            },
            "experiment_rollout": {
                "enabled": True,
                "rollout_percentage": 100.0,
                "feature_state_value": {"type": "string", "value": "control"},
                "multivariate_feature_state_values": [
                    {"multivariate_feature_option": 1, "percentage_allocation": 33.0},
                    {"multivariate_feature_option": 2, "percentage_allocation": 33.0},
                ],
                "audience": {"match": "any", "segments": []},
            },
        }
        self.is_rolled_back = False
        self.completed_variant_key: str | None = None

    async def get_experiment(self, env_key: str, experiment_id: int) -> dict[str, Any]:
        """Return simulated experiment object matching Flagsmith OSS serializer structure."""
        return copy.deepcopy(self._experiment)

    async def get_results(self, env_key: str, experiment_id: int) -> dict[str, Any]:
        """Return Bayesian fixture payload so UI/policy behave deterministically offline."""
        if self._results_path.exists():
            return json.loads(self._results_path.read_text(encoding="utf-8"))
        return {"results": None}

    async def refresh_results(self, env_key: str, experiment_id: int) -> dict[str, Any]:
        """Simulate 202 Accepted refresh in offline mode."""
        return {"status": "accepted", "http_status": 202, "offline": True, "skipped": False}

    async def get_exposures(self, env_key: str, experiment_id: int) -> dict[str, Any]:
        """Return simulated exposure counts matching active variant allocations."""
        return {
            "exposures": {
                "as_of": "2026-11-26T00:00:00Z",
                "is_final": False,
                "payload": {
                    "excluded_identities": 0,
                    "timeseries": {
                        "granularity": "hour",
                        "points": [
                            {
                                "bucket": "2026-11-26T00:00:00Z",
                                "new_identities": {"control": 70, "variant_a": 70, "variant_b": 70},
                            }
                        ],
                    },
                },
            }
        }

    async def pause_and_rollback(
        self,
        env_key: str,
        experiment_id: int,
        *,
        mv_option_ids: list[int],
        actor: str = "human_approved_executor",
    ) -> dict[str, Any]:
        """Mirror RT-01 two-step rollback locally."""
        self._experiment["status"] = "paused"
        self._experiment["experiment_rollout"] = {
            "enabled": True,
            "rollout_percentage": 0.0,
            "feature_state_value": {"type": "string", "value": "control"},
            "multivariate_feature_state_values": [
                {"multivariate_feature_option": opt_id, "percentage_allocation": 0.0}
                for opt_id in (mv_option_ids or [1, 2])
            ],
            "audience": {"match": "any", "segments": []},
        }
        self.is_rolled_back = True
        return {
            "paused": True,
            "rolled_back": True,
            "status": "paused",
            "experiment": copy.deepcopy(self._experiment),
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
        """Mirror FRT-01 winner completion locally using integer mv-option ID."""
        if rollout_decision == "variant":
            if rollout_variant_id is None:
                raise ValueError("rollout_variant_id is required when rollout_decision='variant'")
            matched = [opt for opt in self._mv_options if opt["id"] == rollout_variant_id]
            if not matched:
                raise ValueError(f"Unknown mv_option id: {rollout_variant_id}")
            self.completed_variant_key = str(matched[0]["key"])
        elif rollout_decision == "control":
            self.completed_variant_key = "control"
        self._experiment["status"] = "completed"
        self._experiment["rollout_decision"] = rollout_decision
        self._experiment["rollout_variant"] = rollout_variant_id
        return {
            "completed": True,
            "status": "completed",
            "rollout_decision": rollout_decision,
            "rollout_variant": rollout_variant_id,
            "experiment": copy.deepcopy(self._experiment),
        }
