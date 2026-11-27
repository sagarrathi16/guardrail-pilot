import type { PilotStateResponse, SandboxCompareResult } from "./types";

export class ApiClientError extends Error {
  status: number;
  detail: unknown;

  constructor(message: string, status: number, detail?: unknown) {
    super(message);
    this.status = status;
    this.detail = detail;
  }
}

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json",
      ...(init?.headers ?? {}),
    },
  });

  let parsed: unknown = null;
  try {
    parsed = await resp.json();
  } catch {
    parsed = null;
  }

  if (!resp.ok) {
    const msg =
      parsed && typeof parsed === "object" && "detail" in parsed
        ? typeof (parsed as { detail: unknown }).detail === "string"
          ? (parsed as { detail: string }).detail
          : JSON.stringify((parsed as { detail: unknown }).detail)
        : `HTTP ${resp.status}`;
    throw new ApiClientError(msg, resp.status, parsed);
  }
  return parsed as T;
}

export function fetchPilotState(): Promise<PilotStateResponse> {
  return requestJson<PilotStateResponse>("/api/pilot/state");
}

export function triggerEvaluate(refreshBayesian = false): Promise<unknown> {
  return requestJson(`/api/pilot/evaluate?refresh_bayesian=${refreshBayesian}`, {
    method: "POST",
  });
}

export function triggerCorpusRun(phase: "baseline" | "stress", count?: number): Promise<unknown> {
  return requestJson("/api/pilot/corpus-run", {
    method: "POST",
    body: JSON.stringify({ phase, count }),
  });
}

export function approveDecision(decisionId: number, approvedBy = "operator_ui"): Promise<unknown> {
  return requestJson(`/api/pilot/decisions/${decisionId}/approve`, {
    method: "POST",
    body: JSON.stringify({ approved_by: approvedBy }),
  });
}

export function rejectDecision(
  decisionId: number,
  reason = "Dismissed from Mission Control",
  approvedBy = "operator_ui"
): Promise<unknown> {
  return requestJson(`/api/pilot/decisions/${decisionId}/reject`, {
    method: "POST",
    body: JSON.stringify({ approved_by: approvedBy, reason }),
  });
}

export function resetStage(rearmFlagsmith: boolean): Promise<unknown> {
  return requestJson("/api/pilot/reset", {
    method: "POST",
    body: JSON.stringify({ rearm_flagsmith: rearmFlagsmith }),
  });
}

export function sendTargetExtract(userId: string, invoiceText: string): Promise<unknown> {
  return requestJson("/api/target/extract", {
    method: "POST",
    body: JSON.stringify({ user_id: userId, invoice_text: invoiceText, source_tag: "live_api" }),
  });
}

export function sandboxCompareVariants(
  userId: string,
  invoiceText: string
): Promise<SandboxCompareResult> {
  return requestJson<SandboxCompareResult>("/api/target/sandbox-compare", {
    method: "POST",
    body: JSON.stringify({ user_id: userId, invoice_text: invoiceText, source_tag: "live_api" }),
  });
}
