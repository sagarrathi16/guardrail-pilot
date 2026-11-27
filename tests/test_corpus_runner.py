"""Corpus runner tests verifying 210-doc baseline + stress waves execute via real HTTP routes."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import create_app


def test_corpus_baseline_and_stress_run_via_pilot_endpoint(offline_bundle) -> None:
    app = create_app(
        settings=offline_bundle.settings,
        flag_evaluator=offline_bundle.evaluator,
        mgmt_client=offline_bundle.control,
        start_background_sentinel=False,
    )
    with TestClient(app) as client:
        base_resp = client.post(
            "/api/pilot/corpus-run",
            json={"phase": "baseline", "count": 210},
        )
        assert base_resp.status_code == 200
        base = base_resp.json()["corpus"]
        assert base["total_sent"] == 210
        assert base["ok_200"] >= 200
        assert set(base["per_variant_counts"].keys()) >= {"control", "variant_a", "variant_b"}

        stress_resp = client.post(
            "/api/pilot/corpus-run",
            json={"phase": "stress", "count": 45},
        )
        assert stress_resp.status_code == 200
        stress = stress_resp.json()["corpus"]
        assert stress["total_sent"] == 45
        assert stress["errors"] > 0

        state_resp = client.get("/api/pilot/state")
        assert state_resp.status_code == 200
        assert state_resp.json()["telemetry"]["total_requests"] == 255
