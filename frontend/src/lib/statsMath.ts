import type { PilotStateResponse, TelemetryBucketPoint, UiLoadState } from "../api/types";

export function variantColor(variant: string): string {
  if (variant === "variant_a") return "var(--series-a)";
  if (variant === "variant_b") return "var(--series-b)";
  return "var(--series-control)";
}

export function variantDisplayName(variant: string): string {
  if (variant === "control") return "Control baseline";
  if (variant === "variant_a") return "Variant A (Repair)";
  if (variant === "variant_b") return "Variant B (Fast-parse)";
  return variant;
}

export function verdictDisplayLabel(verdict: string): string {
  switch (verdict) {
    case "BREACH_PROPOSED_ROLLBACK":
      return "Rollback recommended";
    case "PROPOSE_PROMOTE":
      return "Ready to ship";
    case "HOLD_NOISY_CI":
      return "Locked · CI crosses 0%";
    case "HOLD_SRM_ALERT":
      return "Locked · Traffic imbalance";
    default:
      return "Monitoring";
  }
}

export function formatPct(ratio: number | null | undefined, digits = 1): string {
  if (ratio === null || ratio === undefined || Number.isNaN(ratio)) return "—";
  return `${(ratio * 100).toFixed(digits)}%`;
}

export function formatSignedPct(ratio: number | null | undefined, digits = 1): string {
  if (ratio === null || ratio === undefined || Number.isNaN(ratio)) return "—";
  const val = ratio * 100;
  return `${val >= 0 ? "+" : ""}${val.toFixed(digits)}%`;
}

export function computeThresholdPolylinePoints(
  buckets: TelemetryBucketPoint[],
  variant: string,
  width: number,
  height: number,
  padX: number,
  padY: number,
  maxRate: number
): string {
  if (buckets.length === 0) return "";
  const plotW = Math.max(1, width - padX * 2);
  const plotH = Math.max(1, height - padY * 2);
  const ceiling = Math.max(0.05, maxRate);

  return buckets
    .map((b, i) => {
      const rate = Math.min(ceiling, Math.max(0, b.per_variant_error_rate[variant] ?? 0));
      const x = buckets.length === 1 ? padX + plotW / 2 : padX + (i / (buckets.length - 1)) * plotW;
      const y = padY + plotH - (rate / ceiling) * plotH;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");
}

export function mapCiToX(value: number, domainAbs: number, plotLeft: number, plotWidth: number): number {
  const safeAbs = Math.max(0.05, domainAbs);
  const clamped = Math.max(-safeAbs, Math.min(safeAbs, value));
  const norm = (clamped + safeAbs) / (2 * safeAbs);
  return plotLeft + norm * plotWidth;
}

export function isCiCrossingZero(ciLow: number | null | undefined): boolean {
  return ciLow === null || ciLow === undefined || ciLow <= 0;
}

export function classifyUiState(params: {
  initialized: boolean;
  loading: boolean;
  retrying: boolean;
  errorStatus: number | null;
  errorMessage: string | null;
  data: PilotStateResponse | null;
}): UiLoadState {
  if (!params.initialized) return "INITIAL";
  if (params.retrying) return "RETRY";
  if (params.loading && !params.data) return "LOADING";
  if (params.errorStatus === 401 || params.errorStatus === 403) return "PERMISSION_DENIED";
  if (params.errorMessage) return "ERROR";
  if (!params.data || params.data.telemetry.total_requests === 0) return "EMPTY";
  return "SUCCESS";
}
