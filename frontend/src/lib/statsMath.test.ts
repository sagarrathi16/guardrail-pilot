import { describe, expect, it } from "vitest";
import {
  classifyUiState,
  computeThresholdPolylinePoints,
  formatPct,
  formatSignedPct,
  isCiCrossingZero,
  mapCiToX,
} from "./statsMath";
import type { PilotStateResponse } from "../api/types";

describe("statsMath utilities", () => {
  it("formats signed percentages cleanly", () => {
    expect(formatPct(0.052, 1)).toBe("5.2%");
    expect(formatSignedPct(0.123, 1)).toBe("+12.3%");
    expect(formatSignedPct(-0.084, 1)).toBe("-8.4%");
    expect(formatPct(null)).toBe("—");
  });

  it("identifies credible intervals crossing or touching zero", () => {
    expect(isCiCrossingZero(-0.02)).toBe(true);
    expect(isCiCrossingZero(0)).toBe(true);
    expect(isCiCrossingZero(null)).toBe(true);
    expect(isCiCrossingZero(0.014)).toBe(false);
  });

  it("centers 0% lift cleanly in the middle of the CI SVG plot", () => {
    const center = mapCiToX(0, 0.25, 100, 400);
    expect(center).toBe(300);
    expect(mapCiToX(-0.25, 0.25, 100, 400)).toBe(100);
    expect(mapCiToX(0.25, 0.25, 100, 400)).toBe(500);
  });

  it("generates monotonic SVG points for guardrail error buckets", () => {
    const pts = computeThresholdPolylinePoints(
      [
        {
          bucket_index: 0,
          label: "10:00:00",
          window_start: 0,
          window_end: 10,
          per_variant_error_rate: { variant_b: 0.0 },
          per_variant_requests: { variant_b: 10 },
          per_variant_p95_ms: { variant_b: 4.0 },
        },
        {
          bucket_index: 1,
          label: "10:00:10",
          window_start: 10,
          window_end: 20,
          per_variant_error_rate: { variant_b: 0.5 },
          per_variant_requests: { variant_b: 10 },
          per_variant_p95_ms: { variant_b: 5.0 },
        },
      ],
      "variant_b",
      600,
      200,
      40,
      20,
      1.0
    );
    expect(pts).toBe("40.0,180.0 560.0,100.0");
  });

  it("classifies all 7 explicit frontend states without masking failures", () => {
    expect(
      classifyUiState({
        initialized: false,
        loading: true,
        retrying: false,
        errorStatus: null,
        errorMessage: null,
        data: null,
      })
    ).toBe("INITIAL");

    expect(
      classifyUiState({
        initialized: true,
        loading: true,
        retrying: false,
        errorStatus: null,
        errorMessage: null,
        data: null,
      })
    ).toBe("LOADING");

    expect(
      classifyUiState({
        initialized: true,
        loading: true,
        retrying: true,
        errorStatus: null,
        errorMessage: null,
        data: null,
      })
    ).toBe("RETRY");

    expect(
      classifyUiState({
        initialized: true,
        loading: false,
        retrying: false,
        errorStatus: 403,
        errorMessage: "Forbidden",
        data: null,
      })
    ).toBe("PERMISSION_DENIED");

    expect(
      classifyUiState({
        initialized: true,
        loading: false,
        retrying: false,
        errorStatus: 502,
        errorMessage: "Flagsmith offline",
        data: null,
      })
    ).toBe("ERROR");

    const emptyData = {
      telemetry: { total_requests: 0 },
    } as unknown as PilotStateResponse;
    expect(
      classifyUiState({
        initialized: true,
        loading: false,
        retrying: false,
        errorStatus: null,
        errorMessage: null,
        data: emptyData,
      })
    ).toBe("EMPTY");

    const okData = {
      telemetry: { total_requests: 42 },
    } as unknown as PilotStateResponse;
    expect(
      classifyUiState({
        initialized: true,
        loading: false,
        retrying: false,
        errorStatus: null,
        errorMessage: null,
        data: okData,
      })
    ).toBe("SUCCESS");
  });
});
