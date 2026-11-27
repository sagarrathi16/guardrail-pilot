"""Telemetry aggregation, Chi-squared SRM, Bayesian parser, and Sentinel loop tests."""

from __future__ import annotations

from datetime import UTC, datetime

from app.pilot.schemas import RecommendedAction
from app.pilot.sentinel import SentinelWorker
from app.pilot.telemetry import (
    compute_chi_squared_srm_p_value,
    compute_telemetry_summary,
    parse_flagsmith_bayesian_results,
)


def _row(req_id: str, variant: str, status: int = 200, err: str | None = None, lat: float = 12.0):
    return {
        "timestamp": datetime.now(UTC).isoformat(),
        "request_id": req_id,
        "user_id": f"u-{req_id}",
        "variant": variant,
        "http_status": status,
        "latency_ms": lat,
        "error_type": err,
        "error_detail": err,
        "flag_source": "flagsmith_live",
        "source_tag": "live_api",
    }


def test_rolling_telemetry_detects_error_rate_and_latency_breaches() -> None:
    rows = [_row(f"c{i}", "control", 200) for i in range(25)]
    rows.extend(_row(f"a{i}", "variant_a", 200, lat=18.0) for i in range(25))
    # 4 errors out of 25 on variant_b => 16% > 5% ceiling
    for i in range(25):
        if i < 4:
            rows.append(_row(f"b{i}", "variant_b", 422, err="ValidationError"))
        else:
            rows.append(_row(f"b{i}", "variant_b", 200))

    summary = compute_telemetry_summary(
        rows,
        error_rate_max=0.05,
        min_requests=20,
        latency_p95_max_ms=2500.0,
        expected_shares={"control": 0.34, "variant_a": 0.33, "variant_b": 0.33},
    )
    assert summary.total_requests == 75
    assert summary.breaching_variants == ["variant_b"]
    assert summary.variants["variant_b"].error_rate == 0.16
    assert summary.variants["variant_b"].top_error_types["ValidationError"] == 4
    assert len(summary.buckets) == 12


def test_chi_squared_srm_flags_skewed_traffic_over_100_samples() -> None:
    balanced_p = compute_chi_squared_srm_p_value([70, 70, 70], [0.34, 0.33, 0.33])
    assert balanced_p is not None and balanced_p > 0.10

    skewed_p = compute_chi_squared_srm_p_value([180, 10, 10], [0.34, 0.33, 0.33])
    assert skewed_p is not None and skewed_p < 0.001


def test_parse_flagsmith_bayesian_results_normalizes_metrics_and_floors() -> None:
    raw = {
        "results": {
            "as_of": "2026-11-26T00:00:00Z",
            "payload": {
                "srm_p_value": 0.91,
                "metrics": [
                    {
                        "metric_id": 1,
                        "variants": {
                            "control": {"n": 70, "sum": 67.0, "sum_squares": 67.0},
                            "variant_a": {"n": 70, "sum": 69.0, "sum_squares": 69.0},
                            "variant_b": {"n": 70, "sum": 50.0, "sum_squares": 50.0},
                        },
                        "inference": {
                            "variant_a": {
                                "lift": 0.03,
                                "ci_low": -0.02,
                                "ci_high": 0.09,
                                "chance_to_win": 0.84,
                            },
                            "variant_b": {
                                "lift": -0.25,
                                "ci_low": -0.35,
                                "ci_high": -0.14,
                                "chance_to_win": 0.001,
                            },
                        },
                    }
                ],
            },
        }
    }
    snap = parse_flagsmith_bayesian_results(raw, experiment_status="running")
    assert snap.available is True
    assert snap.sample_floor_met is True
    assert snap.srm_detected is False
    assert snap.winning_variant == "variant_a"
    assert snap.win_probability == 0.84
    assert snap.ci_low == -0.02


async def test_sentinel_proposes_pending_decision_and_never_auto_mutates(offline_bundle) -> None:
    store = offline_bundle.store
    for i in range(25):
        r = _row(f"ok-c-{i}", "control", 200)
        store.insert_telemetry(**{k: r[k] for k in ("request_id", "user_id", "variant", "http_status", "latency_ms", "error_type", "error_detail", "flag_source")})
    for i in range(25):
        r = _row(
            f"bad-b-{i}",
            "variant_b",
            422 if i < 10 else 200,
            err="JSONDecodeError" if i < 10 else None,
        )
        store.insert_telemetry(**{k: r[k] for k in ("request_id", "user_id", "variant", "http_status", "latency_ms", "error_type", "error_detail", "flag_source")})

    sentinel = SentinelWorker(
        settings=offline_bundle.settings,
        store=store,
        mgmt=offline_bundle.control,
    )
    ev = await sentinel.run_tick(force_bayesian_fetch=True)
    assert ev.recommended_action == RecommendedAction.ROLLBACK_TO_CONTROL

    # Critical safety assertion: Sentinel MUST NOT mutate Flagsmith directly
    assert offline_bundle.control.is_rolled_back is False
    exp = await offline_bundle.control.get_experiment("offline_test_env_key", 1)
    assert exp["status"] == "running"

    pending = store.get_pending_decision(1)
    assert pending is not None
    assert pending["state"] == "PENDING_APPROVAL"
    assert pending["recommended_action"] == "ROLLBACK_TO_CONTROL"
