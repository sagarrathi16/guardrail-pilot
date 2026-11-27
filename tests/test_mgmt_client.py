"""RealFlagsmithMgmtClient tests: RT-01 two-step rollback, FRT-01 promote ID, persistent 305s cooldown."""

from __future__ import annotations

import json

import httpx
import pytest

from app.adapters.flagsmith_mgmt_real import FlagsmithMgmtError, RealFlagsmithMgmtClient
from app.storage.sqlite import SQLiteStore


def _mock_transport(state: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        state["calls"].append(
            {
                "method": request.method,
                "path": request.url.path,
                "body": json.loads(request.content.decode()) if request.content else None,
            }
        )
        path = request.url.path
        if path.endswith("/experiments/1/") and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "id": 1,
                    "status": state["exp_status"],
                    "rollout_decision": state["rollout_decision"],
                    "rollout_variant": state["rollout_variant"],
                    "feature": {
                        "id": 1,
                        "name": "extraction_pipeline_mode",
                        "multivariate_options": [
                            {"id": 11, "key": "variant_a"},
                            {"id": 12, "key": "variant_b"},
                        ],
                    },
                },
            )
        if path.endswith("/pause/") and request.method == "POST":
            state["exp_status"] = "paused"
            return httpx.Response(200, json={"id": 1, "status": "paused"})
        if path.endswith("/rollout/") and request.method == "PATCH":
            return httpx.Response(200, json={"id": 1, "status": state["exp_status"]})
        if path.endswith("/complete/") and request.method == "POST":
            body = json.loads(request.content.decode())
            state["exp_status"] = "completed"
            state["rollout_decision"] = body["rollout_decision"]
            state["rollout_variant"] = body.get("rollout_variant")
            return httpx.Response(200, json={"id": 1, "status": "completed"})
        if path.endswith("/results/refresh/") and request.method == "POST":
            state["refresh_count"] += 1
            return httpx.Response(202, json={})
        return httpx.Response(404, json={"detail": "not found"})

    return httpx.MockTransport(handler)


async def test_pause_and_rollback_executes_both_pause_and_rollout_patch(tmp_path) -> None:
    state = {
        "calls": [],
        "exp_status": "running",
        "rollout_decision": None,
        "rollout_variant": None,
        "refresh_count": 0,
    }
    store = SQLiteStore(tmp_path / "mgmt.db")
    async with httpx.AsyncClient(
        transport=_mock_transport(state),
        base_url="http://flagsmith.local/api/v1/",
    ) as client:
        mgmt = RealFlagsmithMgmtClient(
            base_url="http://flagsmith.local/api/v1/",
            api_key="master.test_key",
            store=store,
            client=client,
        )
        res = await mgmt.pause_and_rollback("env123", 1, mv_option_ids=[11, 12], actor="judge")

    assert res["paused"] is True
    assert res["rolled_back"] is True
    methods_paths = [(c["method"], c["path"]) for c in state["calls"]]
    assert ("POST", "/api/v1/environments/env123/experiments/1/pause/") in methods_paths
    patch_call = next(c for c in state["calls"] if c["method"] == "PATCH")
    assert patch_call["body"]["rollout_percentage"] == 0.0
    assert patch_call["body"]["feature_state_value"] == {"type": "string", "value": "control"}
    assert [m["percentage_allocation"] for m in patch_call["body"]["multivariate_feature_state_values"]] == [0.0, 0.0]

    audits = store.fetch_audit_logs()
    assert len(audits) == 2
    assert all("master.test_key" not in str(a) for a in audits)
    store.close()


async def test_complete_experiment_sends_integer_rollout_variant_id(tmp_path) -> None:
    state = {
        "calls": [],
        "exp_status": "running",
        "rollout_decision": None,
        "rollout_variant": None,
        "refresh_count": 0,
    }
    store = SQLiteStore(tmp_path / "mgmt_promote.db")
    async with httpx.AsyncClient(
        transport=_mock_transport(state),
        base_url="http://flagsmith.local/api/v1/",
    ) as client:
        mgmt = RealFlagsmithMgmtClient(
            base_url="http://flagsmith.local/api/v1/",
            api_key="master.test_key",
            store=store,
            client=client,
        )
        res = await mgmt.complete_experiment(
            "env123",
            1,
            rollout_decision="variant",
            rollout_variant_id=11,
            actor="operator",
        )
    assert res["completed"] is True
    complete_call = next(c for c in state["calls"] if c["path"].endswith("/complete/"))
    assert complete_call["body"] == {"rollout_decision": "variant", "rollout_variant": 11}
    store.close()


async def test_refresh_results_cooldown_persists_across_restarts(tmp_path) -> None:
    db = tmp_path / "cooldown.db"
    state = {"calls": [], "exp_status": "running", "rollout_decision": None, "rollout_variant": None, "refresh_count": 0}
    store1 = SQLiteStore(db)
    async with httpx.AsyncClient(
        transport=_mock_transport(state),
        base_url="http://flagsmith.local/api/v1/",
    ) as client1:
        mgmt1 = RealFlagsmithMgmtClient(
            base_url="http://flagsmith.local/api/v1/",
            api_key="master.test_key",
            store=store1,
            refresh_cooldown_seconds=305,
            client=client1,
        )
        first = await mgmt1.refresh_results("env123", 1)
    assert first["skipped"] is False
    assert state["refresh_count"] == 1
    store1.close()

    # Recreate client + SQLiteStore simulating process restart within 305s window
    store2 = SQLiteStore(db)
    async with httpx.AsyncClient(
        transport=_mock_transport(state),
        base_url="http://flagsmith.local/api/v1/",
    ) as client2:
        mgmt2 = RealFlagsmithMgmtClient(
            base_url="http://flagsmith.local/api/v1/",
            api_key="master.test_key",
            store=store2,
            refresh_cooldown_seconds=305,
            client=client2,
        )
        second = await mgmt2.refresh_results("env123", 1)
    assert second["skipped"] is True
    assert second["reason"] == "cooldown_active"
    assert state["refresh_count"] == 1
    store2.close()


async def test_pause_and_rollback_fails_closed_if_status_remains_running(tmp_path) -> None:
    def broken_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/experiments/1/") and request.method == "GET":
            return httpx.Response(200, json={"id": 1, "status": "running"})
        return httpx.Response(200, json={"id": 1, "status": "running"})

    store = SQLiteStore(tmp_path / "failclosed.db")
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(broken_handler),
        base_url="http://flagsmith.local/api/v1/",
    ) as client:
        mgmt = RealFlagsmithMgmtClient(
            base_url="http://flagsmith.local/api/v1/",
            api_key="master.test_key",
            store=store,
            client=client,
        )
        with pytest.raises(FlagsmithMgmtError, match="expected paused"):
            await mgmt.pause_and_rollback("env123", 1, mv_option_ids=[11, 12])
    store.close()


async def test_pause_and_rollback_is_idempotent_when_already_paused(tmp_path) -> None:
    """If experiment is already PAUSED in Flagsmith, rollback skips POST /pause/ and enforces 0% rollout."""
    state = {
        "calls": [],
        "exp_status": "paused",
        "rollout_decision": None,
        "rollout_variant": None,
        "refresh_count": 0,
    }
    store = SQLiteStore(tmp_path / "idempotent_pause.db")
    async with httpx.AsyncClient(
        transport=_mock_transport(state),
        base_url="http://flagsmith.local/api/v1/",
    ) as client:
        mgmt = RealFlagsmithMgmtClient(
            base_url="http://flagsmith.local/api/v1/",
            api_key="master.test_key",
            store=store,
            client=client,
        )
        res = await mgmt.pause_and_rollback("env123", 1, mv_option_ids=[11, 12], actor="judge")

    assert res["paused"] is True
    assert res["rolled_back"] is True
    methods_paths = [(c["method"], c["path"]) for c in state["calls"]]
    assert ("POST", "/api/v1/environments/env123/experiments/1/pause/") not in methods_paths
    assert ("PATCH", "/api/v1/environments/env123/experiments/1/rollout/") in methods_paths
    store.close()
