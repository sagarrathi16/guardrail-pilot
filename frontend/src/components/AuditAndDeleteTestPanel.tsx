import type { PilotStateResponse } from "../api/types";

interface Props {
  health: PilotStateResponse["flagsmith_health"];
  extractorMode: PilotStateResponse["extractor_mode"];
  auditLogs: PilotStateResponse["audit_logs"];
}

export function AuditAndDeleteTestPanel({ health, extractorMode, auditLogs }: Props) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 18 }}>
      <div className="m3-compare-grid">
        <div className="m3-mini-card">
          <span className="m3-kpi-label">Flagsmith connection</span>
          <span style={{ fontWeight: 700, fontSize: 15 }}>
            {health.mode === "flagsmith_live" ? "Live server synced" : health.mode}
          </span>
          <span className="mono" style={{ fontSize: 11.5, color: "var(--md-text-muted)" }}>
            {health.api_url}
          </span>
        </div>
        <div className="m3-mini-card">
          <span className="m3-kpi-label">Events delivered</span>
          <span className="num" style={{ fontWeight: 700, fontSize: 15 }}>
            {health.exposure_events_sent} exposures · {health.conversion_events_sent} conversions
          </span>
          <span style={{ fontSize: 12, color: "var(--md-text-muted)" }}>
            Local SDK refresh every {health.refresh_interval_seconds}s
          </span>
        </div>
        <div className="m3-mini-card">
          <span className="m3-kpi-label">Active extractor</span>
          <span style={{ fontWeight: 700, fontSize: 15 }}>
            {extractorMode === "llm" ? "Gemini LLM + repair" : "Deterministic structural"}
          </span>
          <span style={{ fontSize: 12, color: "var(--md-text-muted)" }}>
            Real pipeline mode (no mocks)
          </span>
        </div>
      </div>

      <div>
        <h3 className="m3-card-title" style={{ marginBottom: 10 }}>
          Flagsmith control plane audit log ({auditLogs.length})
        </h3>
        <div className="m3-table-wrap" style={{ maxHeight: 320, overflowY: "auto" }}>
          <table className="m3-table">
            <thead>
              <tr>
                <th>Time (UTC)</th>
                <th>Actor</th>
                <th>Request</th>
                <th>Endpoint</th>
                <th>Duration</th>
              </tr>
            </thead>
            <tbody>
              {auditLogs.length === 0 ? (
                <tr>
                  <td colSpan={5} style={{ color: "var(--md-text-muted)" }}>
                    No Flagsmith updates executed yet.
                  </td>
                </tr>
              ) : (
                auditLogs.map((log) => (
                  <tr key={log.id}>
                    <td className="mono" style={{ fontSize: 12 }}>
                      {log.timestamp.slice(11, 19)}
                    </td>
                    <td style={{ fontSize: 12.5 }}>{log.actor}</td>
                    <td>
                      <span
                        className={
                          log.http_status >= 400
                            ? "m3-chip m3-chip--error"
                            : "m3-chip m3-chip--healthy"
                        }
                      >
                        {log.method} {log.http_status}
                      </span>
                    </td>
                    <td className="mono" style={{ fontSize: 12 }}>
                      {log.endpoint}
                    </td>
                    <td className="num">{log.duration_ms.toFixed(1)} ms</td>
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
