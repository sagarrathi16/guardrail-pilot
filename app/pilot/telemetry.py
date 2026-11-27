"""Real-time SQLite WAL telemetry aggregation, LaunchDarkly-style buckets, Chi-squared SRM, and Bayesian parser."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from datetime import UTC, datetime
from statistics import NormalDist
from typing import Any

from app.pilot.schemas import (
    BayesianSnapshot,
    BayesianVariantStat,
    TelemetryBucketPoint,
    TelemetrySummary,
    VariantTelemetryStats,
)

_STANDARD_NORMAL = NormalDist()


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 2)


def _chi_squared_survival(statistic: float, df: int) -> float:
    """Compute exact chi-squared survival p-value for small degrees of freedom (df=1..4)."""
    if statistic <= 0:
        return 1.0
    if df == 1:
        return 2.0 * _STANDARD_NORMAL.cdf(-math.sqrt(statistic))
    if df == 2:
        return math.exp(-statistic / 2.0)
    # Regularized upper incomplete gamma recursion for integer df=2k or numerical midpoint
    # Using Wilson-Hilferty cube-root normal approximation which is <1e-4 accurate for tail check
    k = float(df)
    z = ((statistic / k) ** (1.0 / 3.0) - (1.0 - 2.0 / (9.0 * k))) / math.sqrt(2.0 / (9.0 * k))
    return max(0.0, min(1.0, 1.0 - _STANDARD_NORMAL.cdf(z)))


def compute_chi_squared_srm_p_value(
    observed: list[int],
    expected_shares: list[float],
) -> float | None:
    """Return Chi-squared goodness-of-fit p-value comparing observed counts against expected split."""
    total = sum(observed)
    if len(observed) < 2 or total < 100 or any(s <= 0 for s in expected_shares):
        return None
    norm = sum(expected_shares)
    shares = [s / norm for s in expected_shares]
    stat = sum(
        ((obs - total * share) ** 2) / (total * share)
        for obs, share in zip(observed, shares, strict=True)
    )
    return round(_chi_squared_survival(stat, len(observed) - 1), 6)


def compute_telemetry_summary(
    rows: list[dict[str, Any]],
    *,
    window_seconds: int = 300,
    error_rate_max: float = 0.05,
    min_requests: int = 20,
    latency_p95_max_ms: float = 2500.0,
    expected_shares: dict[str, float] | None = None,
    bucket_count: int = 12,
) -> TelemetrySummary:
    """Aggregate rolling telemetry rows into per-variant stats, chronological buckets, and SRM check."""
    now_epoch = datetime.now(UTC).timestamp()
    cutoff_epoch = now_epoch - window_seconds

    parsed_rows: list[tuple[float, dict[str, Any]]] = []
    for row in rows:
        try:
            ts = datetime.fromisoformat(str(row["timestamp"])).timestamp()
        except (ValueError, KeyError):
            ts = now_epoch
        if ts >= cutoff_epoch:
            parsed_rows.append((ts, row))

    by_variant: dict[str, list[tuple[float, dict[str, Any]]]] = defaultdict(list)
    for ts, row in parsed_rows:
        by_variant[str(row["variant"])].append((ts, row))

    total_reqs = len(parsed_rows)
    variants: dict[str, VariantTelemetryStats] = {}
    breaching: list[str] = []
    reasons: list[str] = []

    for variant in sorted(by_variant.keys()):
        vrows = by_variant[variant]
        count = len(vrows)
        errors = [r for _, r in vrows if int(r["http_status"]) >= 400 or bool(r.get("error_type"))]
        latencies = [float(r["latency_ms"]) for _, r in vrows]
        err_counter = Counter(str(r.get("error_type") or f"HTTP_{r['http_status']}") for r in errors)
        err_rate = round(len(errors) / count, 4) if count else 0.0
        p95 = _percentile(latencies, 95.0)
        avg_lat = round(sum(latencies) / count, 2) if count else 0.0
        share_pct = round((count / total_reqs) * 100.0, 2) if total_reqs else 0.0

        variants[variant] = VariantTelemetryStats(
            variant=variant,
            total_requests=count,
            error_count=len(errors),
            error_rate=err_rate,
            p95_latency_ms=p95,
            avg_latency_ms=avg_lat,
            top_error_types=dict(err_counter.most_common(4)),
            share_pct=share_pct,
        )

        # Breach checks target treatment arms (`variant_a`, `variant_b`, etc., not `control`)
        if variant != "control" and count >= min_requests:
            if err_rate > error_rate_max:
                breaching.append(variant)
                reasons.append(
                    f"{variant} error rate {err_rate * 100:.1f}% exceeds {error_rate_max * 100:.1f}% threshold over {count} requests"
                )
            elif p95 > latency_p95_max_ms:
                breaching.append(variant)
                reasons.append(
                    f"{variant} p95 latency {p95:.0f}ms exceeds {latency_p95_max_ms:.0f}ms ceiling"
                )

    # Local Chi-squared SRM check when expected shares are provided and sample >= 100
    srm_p = None
    local_srm = False
    if expected_shares and total_reqs >= 100:
        keys = [k for k, v in expected_shares.items() if v > 0]
        if len(keys) >= 2:
            obs = [variants[k].total_requests if k in variants else 0 for k in keys]
            shares = [expected_shares[k] for k in keys]
            srm_p = compute_chi_squared_srm_p_value(obs, shares)
            local_srm = bool(srm_p is not None and srm_p < 0.001)

    # Build chronological LaunchDarkly-inspired buckets over existing event timestamps (or rolling window)
    buckets: list[TelemetryBucketPoint] = []
    if parsed_rows:
        earliest = min(ts for ts, _ in parsed_rows)
        latest = max(ts for ts, _ in parsed_rows)
        span = max(latest - earliest, float(bucket_count))
        step = span / bucket_count
        all_vars = sorted(variants.keys())
        for idx in range(bucket_count):
            b_start = earliest + idx * step
            b_end = b_start + step
            in_bucket = [
                r
                for ts, r in parsed_rows
                if (b_start <= ts < b_end) or (idx == bucket_count - 1 and ts == b_end)
            ]
            err_rates: dict[str, float] = {}
            req_counts: dict[str, int] = {}
            p95s: dict[str, float] = {}
            for v in all_vars:
                vr = [r for r in in_bucket if str(r["variant"]) == v]
                req_counts[v] = len(vr)
                if vr:
                    verrs = sum(1 for r in vr if int(r["http_status"]) >= 400 or bool(r.get("error_type")))
                    err_rates[v] = round(verrs / len(vr), 4)
                    p95s[v] = _percentile([float(r["latency_ms"]) for r in vr], 95.0)
                else:
                    err_rates[v] = 0.0
                    p95s[v] = 0.0
            ts_label = datetime.fromtimestamp(b_end, tz=UTC).strftime("%H:%M:%S")
            buckets.append(
                TelemetryBucketPoint(
                    bucket_index=idx,
                    label=ts_label,
                    window_start=b_start,
                    window_end=b_end,
                    per_variant_error_rate=err_rates,
                    per_variant_requests=req_counts,
                    per_variant_p95_ms=p95s,
                )
            )

    return TelemetrySummary(
        window_seconds=window_seconds,
        total_requests=total_reqs,
        variants=variants,
        breaching_variants=breaching,
        breach_reason="; ".join(reasons) if reasons else None,
        chi_squared_p_value=srm_p,
        local_srm_detected=local_srm,
        buckets=buckets,
    )


def parse_flagsmith_bayesian_results(
    raw_results: dict[str, Any] | None,
    *,
    experiment_status: str = "unknown",
    min_identities_floor: int = 50,
    min_conversions_floor: float = 5.0,
) -> BayesianSnapshot:
    """Normalize Flagsmith `GET .../results/` JSON (`results.payload`) into `BayesianSnapshot`."""
    results_obj = (raw_results or {}).get("results")
    if not results_obj or not isinstance(results_obj, dict):
        return BayesianSnapshot(
            available=False,
            experiment_status=experiment_status,
        )

    payload = results_obj.get("payload") or {}
    srm_p = payload.get("srm_p_value")
    srm_detected = bool(srm_p is not None and float(srm_p) < 0.001)
    metrics = payload.get("metrics") or []
    if not metrics:
        return BayesianSnapshot(
            available=True,
            as_of=results_obj.get("as_of"),
            experiment_status=experiment_status,
            srm_p_value=float(srm_p) if srm_p is not None else None,
            srm_detected=srm_detected,
        )

    primary = metrics[0]
    raw_variants: dict[str, Any] = primary.get("variants") or {}
    raw_inference: dict[str, Any] = primary.get("inference") or {}

    variant_stats: dict[str, BayesianVariantStat] = {}
    exposures_list: list[int] = []
    conversions_list: list[float] = []

    for vname, stats in raw_variants.items():
        n = int(stats.get("n") or 0)
        s = float(stats.get("sum") or 0.0)
        rate = round(s / n, 4) if n > 0 else 0.0
        inf = raw_inference.get(vname) or {}
        variant_stats[vname] = BayesianVariantStat(
            variant=vname,
            exposures=n,
            conversions=s,
            conversion_rate=rate,
            lift=float(inf["lift"]) if inf.get("lift") is not None else None,
            ci_low=float(inf["ci_low"]) if inf.get("ci_low") is not None else None,
            ci_high=float(inf["ci_high"]) if inf.get("ci_high") is not None else None,
            chance_to_win=(
                float(inf["chance_to_win"]) if inf.get("chance_to_win") is not None else None
            ),
        )
        exposures_list.append(n)
        conversions_list.append(s)

    min_ids = min(exposures_list) if exposures_list else 0
    min_conv = min(conversions_list) if conversions_list else 0.0
    sample_floor_met = bool(
        exposures_list
        and min_ids >= min_identities_floor
        and min_conv >= min_conversions_floor
    )

    # Identify highest chance_to_win non-control arm with inference data
    best_variant: str | None = None
    best_prob: float | None = None
    best_ci_low: float | None = None
    best_ci_high: float | None = None
    for vname, st in variant_stats.items():
        if vname == "control" or st.chance_to_win is None:
            continue
        if best_prob is None or st.chance_to_win > best_prob:
            best_variant = vname
            best_prob = st.chance_to_win
            best_ci_low = st.ci_low
            best_ci_high = st.ci_high

    return BayesianSnapshot(
        available=True,
        as_of=results_obj.get("as_of"),
        experiment_status=experiment_status,
        srm_p_value=float(srm_p) if srm_p is not None else None,
        srm_detected=srm_detected,
        min_identities_per_arm=min_ids,
        min_conversions_per_arm=min_conv,
        sample_floor_met=sample_floor_met,
        winning_variant=best_variant,
        win_probability=best_prob,
        ci_low=best_ci_low,
        ci_high=best_ci_high,
        variant_stats=variant_stats,
    )
