"""Protocol interfaces decoupling Flagsmith & LLM backends from domain logic."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class FlagDecision:
    """Result of evaluating an experiment feature flag for a persistent user identity."""

    enabled: bool
    variant: str
    value: Any
    in_experiment: bool
    source: str  # "flagsmith_live" | "flagsmith_offline_doc" | "default_fallback"


class FlagEvaluatorPort(Protocol):
    """Target application port for Flagsmith experimentation evaluation and events."""

    def get_experiment_flag(self, feature_name: str, user_id: str) -> FlagDecision:
        """Deterministically evaluate feature flag and emit $flag_exposure if active."""

    def track_event(self, event_name: str, user_id: str, value: float | None = None) -> None:
        """Track conversion event against persistent user_id."""

    def health_status(self) -> dict[str, Any]:
        """Expose live Flagsmith connectivity and Delete-Test source indicator."""

    def flush_events(self) -> None:
        """Synchronously flush any queued analytics/exposure events."""

    def flush_and_close(self) -> None:
        """Flush buffered events cleanly on shutdown."""


class FlagsmithControlPort(Protocol):
    """Management REST port for Sentinel reads and human-approved Flagsmith mutations."""

    async def get_experiment(self, env_key: str, experiment_id: int) -> dict[str, Any]:
        """Read current experiment status, rollout percentages, and mv-option metadata."""

    async def get_results(self, env_key: str, experiment_id: int) -> dict[str, Any]:
        """Read cached/computed Bayesian results JSON."""

    async def refresh_results(self, env_key: str, experiment_id: int) -> dict[str, Any]:
        """Trigger Flagsmith Bayesian computation (`POST .../results/refresh/`)."""

    async def get_exposures(self, env_key: str, experiment_id: int) -> dict[str, Any]:
        """Read Flagsmith exposure diagnostics."""

    async def pause_and_rollback(
        self,
        env_key: str,
        experiment_id: int,
        *,
        mv_option_ids: list[int],
        actor: str = "human_approved_executor",
    ) -> dict[str, Any]:
        """Execute RT-01 two-step rollback (`pause/` + `PATCH .../rollout/` to 100% control) + verify."""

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
