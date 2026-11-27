import type { PilotStateResponse } from "../api/types";
import {
  formatPct,
  formatSignedPct,
  isCiCrossingZero,
  mapCiToX,
  variantColor,
  variantDisplayName,
} from "../lib/statsMath";

interface Props {
  bayesian: PilotStateResponse["bayesian"];
  telemetry: PilotStateResponse["telemetry"];
  thresholds: PilotStateResponse["thresholds"];
}

export function StatsigHonestyPanel({ bayesian, telemetry, thresholds }: Props) {
  const treatments = ["variant_a", "variant_b"].filter(
    (v) => bayesian.variant_stats[v] !== undefined
  );

  let maxAbs = 0.2;
  for (const v of treatments) {
    const st = bayesian.variant_stats[v];
    if (st.ci_low !== null) maxAbs = Math.max(maxAbs, Math.abs(st.ci_low) * 1.15);
    if (st.ci_high !== null) maxAbs = Math.max(maxAbs, Math.abs(st.ci_high) * 1.15);
  }
  maxAbs = Math.min(1.0, maxAbs);

  const svgWidth = 600;
  const svgHeight = Math.max(88, treatments.length * 42 + 26);
  const plotLeft = 148;
  const plotRight = svgWidth - 132;
  const plotW = plotRight - plotLeft;
  const zeroX = mapCiToX(0, maxAbs, plotLeft, plotW);

  const activeSrmP = bayesian.srm_p_value ?? telemetry.chi_squared_p_value;
  const srmBroken = bayesian.srm_detected || telemetry.local_srm_detected;

  const variantShares = ["control", "variant_a", "variant_b"].map((v) => ({
    variant: v,
    sharePct: telemetry.variants[v]?.share_pct ?? 0,
    count: telemetry.variants[v]?.total_requests ?? 0,
  }));

  return (
    <section className="m3-card" aria-labelledby="statsig-heading">
      <div className="m3-card-head">
        <div>
          <h2 id="statsig-heading" className="m3-card-title">
            Statistical confidence &amp; traffic split
          </h2>
          <p className="m3-card-subtitle">
            Promotion stays locked whenever a 95% credible interval crosses 0% baseline
          </p>
        </div>
        <span
          className={
            srmBroken
              ? "m3-chip m3-chip--error"
              : activeSrmP !== null
                ? "m3-chip m3-chip--healthy"
                : "m3-chip"
          }
          data-testid="srm-status-pill"
        >
          {srmBroken
            ? `Split skewed (p=${activeSrmP?.toFixed(4)})`
            : activeSrmP !== null
              ? `Split balanced (p=${activeSrmP.toFixed(2)})`
              : "Awaiting 100 requests"}
        </span>
      </div>

      {treatments.length > 0 ? (
        <div className="m3-chart-frame">
          <svg
            className="m3-svg"
            viewBox={`0 0 ${svgWidth} ${svgHeight}`}
            role="img"
            aria-label="95 percent Bayesian credible intervals centered around zero percent lift"
          >
            <title>95% Credible Interval vs Baseline (0%)</title>
            <line
              x1={zeroX}
              y1={10}
              x2={zeroX}
              y2={svgHeight - 18}
              stroke="var(--chart-zero)"
              strokeWidth="1.4"
              strokeDasharray="4 3"
            />
            <text
              x={zeroX}
              y={svgHeight - 4}
              textAnchor="middle"
              fill="var(--md-text-muted)"
              fontSize="10"
            >
              0% baseline
            </text>

            {treatments.map((v, idx) => {
              const st = bayesian.variant_stats[v];
              const cy = 28 + idx * 40;
              const crosses = isCiCrossingZero(st.ci_low);
              const barColor = crosses ? "var(--md-warning)" : "var(--md-success)";

              if (st.ci_low === null || st.ci_high === null || st.lift === null) {
                return (
                  <g key={v}>
                    <text x={8} y={cy + 4} fill="var(--md-text)" fontSize="12" fontWeight="600">
                      {variantDisplayName(v)}
                    </text>
                    <text x={plotLeft} y={cy + 4} fill="var(--md-text-muted)" fontSize="11.5">
                      Collecting samples
                    </text>
                  </g>
                );
              }

              const xLow = mapCiToX(st.ci_low, maxAbs, plotLeft, plotW);
              const xHigh = mapCiToX(st.ci_high, maxAbs, plotLeft, plotW);
              const xMid = mapCiToX(st.lift, maxAbs, plotLeft, plotW);

              return (
                <g key={v} data-testid={`ci-row-${v}`}>
                  <text x={8} y={cy + 4} fill="var(--md-text)" fontSize="12" fontWeight="600">
                    {variantDisplayName(v)}
                  </text>
                  <line x1={xLow} y1={cy} x2={xHigh} y2={cy} stroke={barColor} strokeWidth="4" strokeLinecap="round" />
                  <circle cx={xMid} cy={cy} r="5.5" fill={barColor} stroke="var(--md-surface)" strokeWidth="2" />
                  <text x={plotRight + 10} y={cy - 1} fill="var(--md-text)" fontSize="11.5" fontWeight="600">
                    Win {formatPct(st.chance_to_win, 1)}
                  </text>
                  <text x={plotRight + 10} y={cy + 13} fill="var(--md-text-muted)" fontSize="10.5" fontFamily="var(--font-mono)">
                    [{formatSignedPct(st.ci_low)}, {formatSignedPct(st.ci_high)}]
                  </text>
                </g>
              );
            })}
          </svg>
        </div>
      ) : (
        <div className="m3-chart-frame" style={{ padding: "14px 16px" }}>
          <p className="m3-card-subtitle" style={{ margin: 0 }}>
            Run baseline traffic to populate Flagsmith Bayesian confidence intervals.
          </p>
        </div>
      )}

      <div style={{ marginTop: 16 }}>
        <div className="m3-split-track" aria-label="Observed traffic split">
          {variantShares.map((s) => (
            <div
              key={s.variant}
              style={{
                width: `${s.sharePct}%`,
                backgroundColor: variantColor(s.variant),
              }}
              title={`${variantDisplayName(s.variant)}: ${s.sharePct.toFixed(1)}%`}
            />
          ))}
        </div>
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            flexWrap: "wrap",
            gap: 8,
            marginTop: 8,
            fontSize: 12.5,
            color: "var(--md-text-muted)",
          }}
        >
          <span>
            {variantShares
              .map((s) => {
                const short =
                  s.variant === "control"
                    ? "Control"
                    : s.variant === "variant_a"
                      ? "Variant A"
                      : "Variant B";
                return `${short} ${s.sharePct.toFixed(0)}%`;
              })
              .join(" · ")}
          </span>
          <span className="num">
            Sample floor: {bayesian.min_identities_per_arm}/{thresholds.min_identities_floor} users ·{" "}
            {Math.round(bayesian.min_conversions_per_arm)}/{thresholds.min_conversions_floor} conversions
          </span>
        </div>
      </div>
    </section>
  );
}
