import { useState } from "react";
import { ApiClientError, sandboxCompareVariants, sendTargetExtract } from "../api/client";
import type { PilotStateResponse, SandboxCompareResult } from "../api/types";
import { variantColor, variantDisplayName } from "../lib/statsMath";

const PRESETS = [
  {
    id: "clean",
    label: "Clean JSON invoice",
    text: JSON.stringify(
      {
        invoice_id: "INV-LIVE-201",
        vendor_name: "Acme Cloud Infrastructure",
        amount: 1490.0,
        currency: "USD",
        due_date: "2026-12-20",
        line_items: ["Kubernetes cluster", "Audit logging"],
      },
      null,
      2
    ),
  },
  {
    id: "messy_prose",
    label: "Messy INR prose",
    text: "Invoice INV-9001 from Acme Freight India Pvt Ltd. Total: Rs 1,240.50 approx due next Friday for pallet storage and airport customs handling.",
  },
  {
    id: "markdown_fence",
    label: "Markdown + DD/MM/YYYY",
    text: '```json\n{"invoice_id": "INV-9002", "vendor_name": "Northstar Logistics", "amount": "1,490.00", "currency": "INR", "due_date": "18/12/2026", "line_items": ["cloud compute", "egress"]}\n```\nNote: Approved by ops.',
  },
];

interface Props {
  recentEvents: PilotStateResponse["recent_events"];
  onTelemetryUpdated: () => Promise<void>;
}

export function CrowdLabPanel({ recentEvents, onTelemetryUpdated }: Props) {
  const [userId, setUserId] = useState("judge-demo-007");
  const [invoiceText, setInvoiceText] = useState(PRESETS[1].text);
  const [submitting, setSubmitting] = useState(false);
  const [liveOutcome, setLiveOutcome] = useState<{
    ok: boolean;
    status: number;
    body: Record<string, unknown>;
  } | null>(null);
  const [compareOutcome, setCompareOutcome] = useState<SandboxCompareResult | null>(null);

  async function handleLiveSend() {
    setSubmitting(true);
    setLiveOutcome(null);
    try {
      const body = (await sendTargetExtract(
        userId.trim() || "guest-user",
        invoiceText
      )) as Record<string, unknown>;
      setLiveOutcome({ ok: true, status: 200, body });
    } catch (err) {
      if (err instanceof ApiClientError) {
        const detail =
          err.detail && typeof err.detail === "object"
            ? (err.detail as Record<string, unknown>)
            : { message: err.message };
        setLiveOutcome({ ok: false, status: err.status, body: detail });
      } else {
        setLiveOutcome({ ok: false, status: 500, body: { message: String(err) } });
      }
    } finally {
      setSubmitting(false);
      await onTelemetryUpdated();
    }
  }

  async function handleSandboxCompare() {
    setSubmitting(true);
    setCompareOutcome(null);
    try {
      const res = await sandboxCompareVariants(userId.trim() || "guest-user", invoiceText);
      setCompareOutcome(res);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="m3-lab-grid">
      <div>
        <div className="m3-field">
          <span className="m3-label">Sample inputs</span>
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            {PRESETS.map((p) => (
              <button
                key={p.id}
                type="button"
                className="m3-btn"
                style={{ minHeight: 34, padding: "0 14px", fontSize: 12.5 }}
                onClick={() => setInvoiceText(p.text)}
              >
                {p.label}
              </button>
            ))}
          </div>
        </div>

        <div className="m3-field">
          <label htmlFor="crowd-user-id" className="m3-label">
            User identifier
          </label>
          <input
            id="crowd-user-id"
            className="m3-input mono"
            value={userId}
            onChange={(e) => setUserId(e.target.value)}
            placeholder="e.g. customer-042"
          />
        </div>

        <div className="m3-field">
          <label htmlFor="crowd-invoice-text" className="m3-label">
            Invoice text
          </label>
          <textarea
            id="crowd-invoice-text"
            className="m3-textarea"
            value={invoiceText}
            onChange={(e) => setInvoiceText(e.target.value)}
          />
        </div>

        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          <button
            type="button"
            className="m3-btn m3-btn--filled"
            disabled={submitting || !invoiceText.trim()}
            onClick={handleLiveSend}
            data-testid="btn-live-extract"
          >
            {submitting ? "Sending..." : "Send live request"}
          </button>
          <button
            type="button"
            className="m3-btn"
            disabled={submitting || !invoiceText.trim()}
            onClick={handleSandboxCompare}
            data-testid="btn-sandbox-compare"
          >
            Compare all 3 variants
          </button>
        </div>

        {liveOutcome && (
          <div className="m3-mini-card" style={{ marginTop: 14 }} data-testid="live-extract-result">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <span className={liveOutcome.ok ? "m3-chip m3-chip--healthy" : "m3-chip m3-chip--error"}>
                {liveOutcome.ok ? "200 Valid extraction" : `${liveOutcome.status} Failed validation`}
              </span>
              <span className="mono" style={{ fontSize: 12, color: "var(--md-text-muted)" }}>
                {String(liveOutcome.body.variant ?? "")}
              </span>
            </div>
            <details className="m3-details">
              <summary>Inspect payload</summary>
              <pre className="m3-code-pre">{JSON.stringify(liveOutcome.body, null, 2)}</pre>
            </details>
          </div>
        )}

        {compareOutcome && (
          <div className="m3-compare-grid" data-testid="sandbox-compare-grid">
            {["control", "variant_a", "variant_b"].map((v) => {
              const out = compareOutcome.outcomes[v];
              return (
                <div key={v} className="m3-mini-card">
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                    <span style={{ fontWeight: 700, fontSize: 12.5, color: variantColor(v) }}>
                      {variantDisplayName(v)}
                    </span>
                    <span className={out?.ok ? "m3-chip m3-chip--healthy" : "m3-chip m3-chip--error"}>
                      {out?.ok ? "200 OK" : out?.error_type || "Error"}
                    </span>
                  </div>
                  <div style={{ fontSize: 12, color: "var(--md-text-secondary)", wordBreak: "break-word" }}>
                    {out?.ok
                      ? `${out.extraction?.currency} ${out.extraction?.amount} · Due ${out.extraction?.due_date}`
                      : out?.error}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>

      <div>
        <h3 className="m3-card-title" style={{ marginBottom: 10 }}>
          Recent requests ({recentEvents.length})
        </h3>
        <div className="m3-table-wrap" style={{ maxHeight: 360, overflowY: "auto" }}>
          <table className="m3-table">
            <thead>
              <tr>
                <th>Identity</th>
                <th>Assigned variant</th>
                <th>Outcome</th>
                <th>Latency</th>
              </tr>
            </thead>
            <tbody>
              {recentEvents.length === 0 ? (
                <tr>
                  <td colSpan={4} style={{ color: "var(--md-text-muted)" }}>
                    No requests yet. Run a baseline batch or send a live invoice.
                  </td>
                </tr>
              ) : (
                recentEvents.map((ev) => (
                  <tr key={ev.id}>
                    <td className="mono" style={{ fontSize: 12 }}>
                      {ev.user_id}
                    </td>
                    <td style={{ fontWeight: 600, color: variantColor(ev.variant) }}>
                      {variantDisplayName(ev.variant)}
                    </td>
                    <td>
                      <span
                        className={
                          ev.http_status >= 400
                            ? "m3-chip m3-chip--error"
                            : "m3-chip m3-chip--healthy"
                        }
                      >
                        {ev.http_status}
                        {ev.error_type ? ` · ${ev.error_type}` : ""}
                      </span>
                    </td>
                    <td className="num">{ev.latency_ms.toFixed(1)} ms</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
