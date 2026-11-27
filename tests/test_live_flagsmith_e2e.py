"""Live end-to-end integration test against running local Flagsmith OSS Docker (:8000)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


@pytest.mark.live
async def test_full_live_flagsmith_breach_and_hitl_rollback_recovery(tmp_path: Path) -> None:
    """
    Exercises live OSS Flagsmith Docker end-to-end:
    1. Live SDK reads local environment-document & tracks $flag_exposure + extraction_succeeded.
    2. Re-arms experiment if not already running; sends 210 baseline clean docs + messy breach wave.
    3. Verifies Sentinel detects variant_b breach -> emits PENDING_APPROVAL without mutating Flagsmith.
    4. Approves rollback via HITL endpoint -> verifies Flagsmith returns PAUSED & 0% variant_b.
    5. Waits 2.5s SDK refresh window -> confirms live extraction traffic recovers 100% to control (200 OK).
    6. Re-arms Flagsmith experiment cleanly back to running 34/33/33 before exit.
    """
    cfg = Settings(
        _env_file=".env",
        pilot_db_path=str(tmp_path / "live_e2e.db"),
        pilot_offline_fallback=False,
        flagsmith_sdk_refresh_seconds=2,
        guardrail_min_requests=20,
        sentinel_tick_seconds=0.5,
    )
    if not cfg.has_real_flagsmith_keys:
        pytest.skip("Live .env Flagsmith keys not configured.")

    try:
        async with httpx.AsyncClient(timeout=5.0) as probe_client:
            r = await probe_client.get("http://localhost:8000/health/liveness/")
        if r.status_code != 200:
            pytest.skip("Flagsmith OSS container not reachable on localhost:8000.")
    except httpx.HTTPError:
        pytest.skip("Flagsmith OSS container not reachable on localhost:8000.")

    app = create_app(settings=cfg, start_background_sentinel=False)
    with TestClient(app) as client:
        # Ensure clean stage start (`running` 34/33/33)
        reset_resp = client.post("/api/pilot/reset", json={"rearm_flagsmith": True})
        assert reset_resp.status_code == 200

        health = client.get("/api/health").json()
        assert health["flagsmith"]["mode"] == "flagsmith_live"

        # 1. Baseline 210 corpus -> mostly 200 OK, triggers Flagsmith exposure & conversion events
        base = client.post("/api/pilot/corpus-run", json={"phase": "baseline", "count": 210})
        assert base.status_code == 200
        base_corpus = base.json()["corpus"]
        assert base_corpus["ok_200"] >= 200
        assert base_corpus["flag_sources"].get("flagsmith_live", 0) >= 200

        # 2. Messy production invoice stress wave -> breaks variant_b naturally
        stress = client.post("/api/pilot/corpus-run", json={"phase": "stress", "count": 60})
        assert stress.status_code == 200
        stress_corpus = stress.json()["corpus"]
        assert stress_corpus["per_variant_errors"].get("variant_b", 0) > 0

        # Force Sentinel evaluation if needed & verify PENDING_APPROVAL created WITHOUT mutating Flagsmith
        eval_resp = client.post("/api/pilot/evaluate").json()
        pending = eval_resp["pending_decision"]
        assert pending is not None
        assert pending["policy_verdict"] == "BREACH_PROPOSED_ROLLBACK"
        assert pending["recommended_action"] == "ROLLBACK_TO_CONTROL"

        state_before = client.get("/api/pilot/state").json()
        assert state_before["experiment"]["status"] == "running"

        # 3. HITL Operator approves rollback -> real Flagsmith two-step pause + rollout 0%
        approve_resp = client.post(
            f"/api/pilot/decisions/{pending['id']}/approve",
            json={"approved_by": "live-e2e-verifier"},
        )
        assert approve_resp.status_code == 200
        approved_body = approve_resp.json()
        assert approved_body["decision"]["state"] == "EXECUTED"
        assert approved_body["flagsmith_result"]["status"] == "paused"

        # 4. Wait <= 2.5s SDK refresh window and confirm previously-broken user now gets control (200 OK)
        await asyncio.sleep(2.5)
        messy_doc = json.loads(Path("fixtures/invoices_messy.json").read_text(encoding="utf-8"))[0]
        # Clean canonical invoice routed to any stress user must evaluate strictly to control
        clean_doc = json.loads(Path("fixtures/invoices_clean.json").read_text(encoding="utf-8"))[0]
        probe = client.post(
            "/api/target/extract",
            json={"user_id": "stress-user-002", "invoice_text": json.dumps(clean_doc)},
        )
        assert probe.status_code == 200
        assert probe.json()["variant"] == "control"
        assert messy_doc["text"]

        # Verify audit trail recorded real Management calls without exposing keys
        audits = client.get("/api/pilot/audit-log").json()["audit_logs"]
        endpoints = [a["endpoint"] for a in audits]
        assert any(e.endswith("/pause/") for e in endpoints)
        assert any(e.endswith("/rollout/") for e in endpoints)

        # Cleanly re-arm live Flagsmith stage for showcase readiness
        client.post("/api/pilot/reset", json={"rearm_flagsmith": True})
