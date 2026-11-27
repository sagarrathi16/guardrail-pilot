"""HITL Decision Gate workflow tests: approve, reject, no-op lock, and fail-closed error recovery."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.pilot.executor import DecisionGateError, HumanDecisionExecutor
from app.pilot.sentinel import SentinelWorker


class FailingMgmtClient:
    """Test double simulating Flagsmith API 502 outage during HITL approval."""

    async def get_experiment(self, env_key: str, experiment_id: int):
        return {
            "id": 1,
            "status": "running",
            "feature": {"id": 1, "multivariate_options": [{"id": 1, "key": "variant_a"}]},
        }

    async def get_results(self, env_key: str, experiment_id: int):
        return {"results": None}

    async def refresh_results(self, env_key: str, experiment_id: int):
        return {"skipped": True}

    async def get_exposures(self, env_key: str, experiment_id: int):
        return {"exposures": None}

    async def pause_and_rollback(self, env_key: str, experiment_id: int, *, mv_option_ids, actor="test"):
        raise RuntimeError("Upstream Flagsmith 502 Bad Gateway")

    async def complete_experiment(self, env_key: str, experiment_id: int, *, rollout_decision, rollout_variant_id=None, actor="test"):
        raise RuntimeError("Upstream Flagsmith 502 Bad Gateway")


def _seed_breach(store) -> dict:
    return store.upsert_pending_decision(
        experiment_id=1,
        policy_verdict="BREACH_PROPOSED_ROLLBACK",
        recommended_action="ROLLBACK_TO_CONTROL",
        brief={
            "headline": "Pause variant_b",
            "explanation": "15 failures",
            "impact_summary": "100% control",
            "recommended_action": "ROLLBACK_TO_CONTROL",
            "confidence_note": "High",
            "generated_by": "deterministic_template",
        },
        api_diff={
            "steps": [{"step": 1, "method": "POST", "endpoint": "/pause/", "payload": {}}]
        },
    )


def test_hitl_approve_rollback_updates_flagsmith_and_returns_executed(offline_bundle) -> None:
    app = create_app(
        settings=offline_bundle.settings,
        flag_evaluator=offline_bundle.evaluator,
        mgmt_client=offline_bundle.control,
        start_background_sentinel=False,
    )
    with TestClient(app) as client:
        dec = _seed_breach(app.state.store)
        resp = client.post(
            f"/api/pilot/decisions/{dec['id']}/approve",
            json={"approved_by": "judge-1"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["decision"]["state"] == "EXECUTED"
        assert body["decision"]["approved_by"] == "judge-1"
        assert offline_bundle.control.is_rolled_back is True
        assert body["flagsmith_result"]["status"] == "paused"

        # Immediately verifying target request routes strictly to control after rollback
        target_resp = client.post(
            "/api/target/extract",
            json={
                "user_id": "any-user-999",
                "invoice_text": '{"invoice_id":"INV-5","vendor_name":"Acme","amount":100,"currency":"USD","due_date":"2026-12-20","line_items":["item"]}',
            },
        )
        assert target_resp.status_code == 200
        assert target_resp.json()["variant"] == "control"


def test_hitl_reject_dismisses_without_mutating_flagsmith(offline_bundle) -> None:
    app = create_app(
        settings=offline_bundle.settings,
        flag_evaluator=offline_bundle.evaluator,
        mgmt_client=offline_bundle.control,
        start_background_sentinel=False,
    )
    with TestClient(app) as client:
        dec = _seed_breach(app.state.store)
        resp = client.post(
            f"/api/pilot/decisions/{dec['id']}/reject",
            json={"approved_by": "operator", "reason": "Known transient burst"},
        )
        assert resp.status_code == 200
        assert resp.json()["decision"]["state"] == "REJECTED"
        assert offline_bundle.control.is_rolled_back is False


def test_hitl_blocks_noop_execution_attempt(offline_bundle) -> None:
    app = create_app(
        settings=offline_bundle.settings,
        flag_evaluator=offline_bundle.evaluator,
        mgmt_client=offline_bundle.control,
        start_background_sentinel=False,
    )
    with TestClient(app) as client:
        dec = app.state.store.upsert_pending_decision(
            experiment_id=1,
            policy_verdict="HOLD_NOISY_CI",
            recommended_action="NO_OP",
            brief={
                "headline": "Hold",
                "explanation": "Noisy",
                "impact_summary": "None",
                "recommended_action": "NO_OP",
                "confidence_note": "Locked",
                "generated_by": "deterministic_template",
            },
            api_diff={},
        )
        resp = client.post(
            f"/api/pilot/decisions/{dec['id']}/approve",
            json={"approved_by": "attacker"},
        )
        assert resp.status_code == 409


async def test_hitl_execution_failure_stays_retryable_fail_closed(offline_bundle) -> None:
    store = offline_bundle.store
    failing_mgmt = FailingMgmtClient()
    sentinel = SentinelWorker(
        settings=offline_bundle.settings,
        store=store,
        mgmt=failing_mgmt,  # type: ignore[arg-type]
    )
    executor = HumanDecisionExecutor(
        settings=offline_bundle.settings,
        store=store,
        mgmt=failing_mgmt,  # type: ignore[arg-type]
        sentinel=sentinel,
    )
    dec = _seed_breach(store)
    with pytest.raises(DecisionGateError, match="502 Bad Gateway"):
        await executor.approve(decision_id=dec["id"], approved_by="ops")

    # State transitioned to EXECUTION_FAILED and remains surfaced by get_pending_decision for retry
    pending = store.get_pending_decision(1)
    assert pending is not None
    assert pending["state"] == "EXECUTION_FAILED"
    assert "502 Bad Gateway" in pending["execution_error"]
