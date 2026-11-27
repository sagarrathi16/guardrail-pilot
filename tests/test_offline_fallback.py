"""Explicit --offline-fallback isolation and fail-closed startup tests."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def test_offline_fallback_requires_explicit_opt_in_when_live_keys_missing(tmp_path) -> None:
    """Default mode fails closed cleanly if live keys are absent rather than silently faking Flagsmith."""
    cfg = Settings(
        _env_file=None,
        pilot_db_path=str(tmp_path / "failclosed.db"),
        pilot_offline_fallback=False,
        flagsmith_server_key="",
        flagsmith_api_key="",
    )
    with pytest.raises(RuntimeError, match="Live Flagsmith keys missing"), TestClient(
        create_app(settings=cfg, start_background_sentinel=False)
    ):
        pass


def test_explicit_offline_fallback_announces_mode_and_serves_full_loop(offline_bundle) -> None:
    app = create_app(
        settings=offline_bundle.settings,
        flag_evaluator=offline_bundle.evaluator,
        mgmt_client=offline_bundle.control,
        start_background_sentinel=False,
    )
    with TestClient(app) as client:
        health = client.get("/api/health").json()
        assert health["offline_fallback"] is True
        assert health["flagsmith"]["mode"] == "flagsmith_offline_doc"
        assert health["extractor_mode"] == "deterministic_structural"

        compare = client.post(
            "/api/target/sandbox-compare",
            json={
                "user_id": "judge-sandbox",
                "invoice_text": "Invoice INV-9001 from Acme Freight. Total: Rs 1,240.50 approx due next Friday for pallet storage.",
            },
        ).json()
        assert compare["outcomes"]["variant_a"]["ok"] is True
        assert compare["outcomes"]["variant_b"]["ok"] is False
