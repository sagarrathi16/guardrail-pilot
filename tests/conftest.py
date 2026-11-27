"""Shared pytest fixtures cleanly isolating SQLite WAL paths and adapter transports."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest

from app.adapters.offline_fallback import OfflineFlagEvaluator, OfflineFlagsmithControl
from app.adapters.ports import FlagDecision
from app.config import Settings
from app.storage.sqlite import SQLiteStore


class StubFlagEvaluator:
    """Explicit test double for unit-testing route telemetry & error trapping per variant."""

    def __init__(self, variant: str = "variant_b", source: str = "test_stub") -> None:
        self.variant = variant
        self.source = source
        self.tracked_events: list[tuple[str, str, float | None]] = []

    def get_experiment_flag(self, feature_name: str, user_id: str) -> FlagDecision:
        return FlagDecision(
            enabled=True,
            variant=self.variant,
            value=self.variant,
            in_experiment=self.variant != "control",
            source=self.source,
        )

    def track_event(self, event_name: str, user_id: str, value: float | None = None) -> None:
        self.tracked_events.append((event_name, user_id, value))

    def health_status(self) -> dict[str, Any]:
        return {
            "connected": False,
            "mode": self.source,
            "api_url": "test://local",
            "events_url": "test://events",
            "refresh_interval_seconds": 1,
            "local_evaluation": True,
            "environment_updated_at": None,
            "exposure_events_sent": len(self.tracked_events),
            "conversion_events_sent": len(self.tracked_events),
            "last_error": None,
        }

    def flush_events(self) -> None:
        pass

    def flush_and_close(self) -> None:
        pass


@dataclass
class OfflineBundle:
    settings: Settings
    evaluator: OfflineFlagEvaluator
    control: OfflineFlagsmithControl
    store: SQLiteStore


@pytest.fixture
def isolated_settings(tmp_path) -> Settings:
    """Return isolated offline-enabled Settings pointing to temp SQLite DB."""
    db_file = tmp_path / "pilot_test.db"
    return Settings(
        _env_file=None,
        pilot_db_path=str(db_file),
        pilot_offline_fallback=True,
        flagsmith_env_key="offline_test_env_key",
        flagsmith_api_key="test_mgmt_key",
        flagsmith_server_key="ser.test_key",
        flagsmith_experiment_id=1,
        guardrail_error_rate_max=0.05,
        guardrail_min_requests=20,
        guardrail_latency_p95_max_ms=2500.0,
        sentinel_tick_seconds=0.2,
        bayesian_poll_seconds=2.0,
    )


@pytest.fixture
def offline_bundle(isolated_settings: Settings) -> Iterator[OfflineBundle]:
    """Create wired offline store, evaluator, and mock Flagsmith control."""
    ctrl = OfflineFlagsmithControl()
    evaluator = OfflineFlagEvaluator(
        offline_doc_path=isolated_settings.flagsmith_offline_env_path,
        control_state=ctrl,
    )
    store = SQLiteStore(isolated_settings.pilot_db_path)
    try:
        yield OfflineBundle(
            settings=isolated_settings,
            evaluator=evaluator,
            control=ctrl,
            store=store,
        )
    finally:
        store.close()
