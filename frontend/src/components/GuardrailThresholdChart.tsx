import type { PilotStateResponse } from "../api/types";
import {
  computeThresholdPolylinePoints,
  formatPct,
  variantColor,
  variantDisplayName,
} from "../lib/statsMath";

interface Props {
  telemetry: PilotStateResponse["telemetry"];
  allocations: Record<string, number>;
  thresholds: PilotStateResponse["thresholds"];
}

export function GuardrailThresholdChart({ telemetry, allocations, thresholds }: Props) {
  const variantOrder = Array.from(
    new Set(["control", "variant_a", "variant_b", ...Object.keys(telemetry.variants)])
  ).filter((v) => telemetry.variants[v] || allocations[v] !== undefined);

  const width = 640;
  const height = 185;
  const padX = 44;
  const padY = 20;
  const threshold = thresholds.error_rate_max;

  let observedMax = threshold * 2.4;
  for (const b of telemetry.buckets) {
    for (const rate of Object.values(b.per_variant_error_rate)) {
      if (rate > observedMax) observedMax = Math.min(1.0, rate * 1.15);
    }
  }
  const plotH = height - padY * 2;
  const thresholdY = padY + plotH - (threshold / observedMax) * plotH;

  return (
    <section className="m3-card" aria-labelledby="guardrail-heading">
      <div className="m3-card-head">
        <div>
          <h2 id="guardrail-heading" className="m3-card-title">
            Error rate monitor
          </h2>
          <p className="m3-card-subtitle">
            Rolling 5-minute failure rate across variants ({formatPct(threshold)} safety ceiling)
          </p>
        </div>
        <span
          className={
            telemetry.breaching_variants.length > 0
              ? "m3-chip m3-chip--error"
              : "m3-chip m3-chip--healthy"
          }
          data-testid="guardrail-status-pill"
        >
          {telemetry.breaching_variants.length > 0
            ? `Breach on ${telemetry.breaching_variants.join(", ")}`
            : "Within safety threshold"}
        </span>
      </div>

      <div className="m3-chart-frame">
        <svg
          className="m3-svg"
          viewBox={`0 0 ${width} ${height}`}
          role="img"
          aria-label="Error rate per variant against 5 percent safety ceiling"
        >
          <title>Error rate vs 5% safety limit</title>
          {[0, 0.5, 1].map((frac) => {
            const y = padY + plotH * (1 - frac);
            const pctLabel = `${(observedMax * frac * 100).toFixed(0)}%`;
            return (
              <g key={frac}>
                <line
                  x1={padX}
                  y1={y}
                  x2={width - padX}
                  y2={y}
                  stroke="var(--chart-grid)"
                  strokeWidth="1"
                />
                <text
                  x={padX - 8}
                  y={y + 4}
                  textAnchor="end"
                  fill="var(--md-text-muted)"
                  fontSize="11"
                  fontFamily="var(--font-mono)"
                >
                  {pctLabel}
                </text>
              </g>
            );
          })}

          <line
            x1={padX}
            y1={thresholdY}
            x2={width - padX}
            y2={thresholdY}
            stroke="var(--md-error)"
            strokeWidth="1.5"
            strokeDasharray="6 4"
          />
          <text
            x={width - padX}
            y={Math.max(12, thresholdY - 6)}
            textAnchor="end"
            fill="var(--md-error)"
            fontSize="10.5"
            fontWeight="600"
          >
            5% ceiling
          </text>

          {variantOrder.map((v) => {
            const pts = computeThresholdPolylinePoints(
              telemetry.buckets,
              v,
              width,
              height,
              padX,
              padY,
              observedMax
            );
            if (!pts) return null;
            return (
              <polyline
                key={v}
                fill="none"
                stroke={variantColor(v)}
                strokeWidth={v === "variant_b" ? "2.8" : "2.2"}
                strokeLinecap="round"
                strokeLinejoin="round"
                points={pts}
              />
            );
          })}

          {telemetry.buckets.length > 0 && (
            <>
              <text x={padX} y={height - 4} fill="var(--md-text-muted)" fontSize="10">
                {telemetry.buckets[0].label}
              </text>
              <text
                x={width - padX}
                y={height - 4}
                textAnchor="end"
                fill="var(--md-text-muted)"
                fontSize="10"
              >
                {telemetry.buckets[telemetry.buckets.length - 1].label} UTC
              </text>
            </>
          )}
        </svg>
      </div>

      <div className="m3-table-wrap" style={{ marginTop: 14 }}>
        <table className="m3-table">
          <thead>
            <tr>
              <th>Variant</th>
              <th>Traffic</th>
              <th>Requests</th>
              <th>Error rate</th>
              <th>p95 latency</th>
            </tr>
          </thead>
          <tbody>
            {variantOrder.map((v) => {
              const st = telemetry.variants[v];
              const isBad = telemetry.breaching_variants.includes(v);
              return (
                <tr key={v} data-testid={`telemetry-row-${v}`}>
                  <td style={{ fontWeight: 600 }}>
                    <span
                      className="m3-arm-dot"
                      style={{ backgroundColor: variantColor(v) }}
                      aria-hidden="true"
                    />
                    {variantDisplayName(v)}
                  </td>
                  <td className="num">
                    {allocations[v] !== undefined ? `${allocations[v].toFixed(0)}%` : "—"}
                  </td>
                  <td className="num">
                    {st ? `${st.total_requests} (${st.error_count} err)` : "0"}
                  </td>
                  <td className="num">
                    <span
                      className={
                        isBad
                          ? "m3-chip m3-chip--error"
                          : st && st.total_requests > 0
                            ? "m3-chip m3-chip--healthy"
                            : "m3-chip"
                      }
                    >
                      {st ? formatPct(st.error_rate) : "0.0%"}
                    </span>
                  </td>
                  <td className="num">{st ? `${st.p95_latency_ms.toFixed(1)} ms` : "—"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}
