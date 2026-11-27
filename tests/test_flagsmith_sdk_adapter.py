"""Flagsmith SDK resilience, offline doc fallback transparency, and URL validation tests."""

from __future__ import annotations

import pytest

from app.adapters.flagsmith_sdk_real import RealFlagsmithSDKAdapter
from app.config import Settings


def test_events_url_normalizer_enforces_local_api_slash_trap() -> None:
    """Trap #2 guard: `/api/v1/` is rewritten automatically to `/api/` so SDK reaches `/api/v1/events`."""
    s = Settings(_env_file=None, flagsmith_events_url="http://localhost:8000/api/v1/")
    assert s.flagsmith_events_url == "http://localhost:8000/api/"


def test_sdk_adapter_requires_non_empty_server_key() -> None:
    with pytest.raises(ValueError, match="FLAGSMITH_SERVER_KEY"):
        RealFlagsmithSDKAdapter(
            server_key="",
            api_url="http://localhost:8000/api/v1/",
            events_url="http://localhost:8000/api/",
        )


def test_sdk_adapter_falls_back_cleanly_to_offline_doc_when_live_unreachable() -> None:
    """When live Flagsmith server is unreachable on startup, SDK falls back cleanly to LocalFileHandler."""
    adapter = RealFlagsmithSDKAdapter(
        server_key="ser.unreachable_test_key",
        api_url="http://127.0.0.1:59999/api/v1/",
        events_url="http://127.0.0.1:59999/api/",
        offline_doc_path="fixtures/offline_environment.json",
    )
    decision = adapter.get_experiment_flag("extraction_pipeline_mode", "offline-fallback-check-1")
    assert decision.enabled is True
    assert decision.variant in ("control", "variant_a", "variant_b")
    assert decision.source == "flagsmith_offline_doc"
    assert adapter.health_status()["mode"] == "flagsmith_offline_doc"
    adapter.flush_and_close()
