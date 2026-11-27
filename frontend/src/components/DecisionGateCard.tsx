import type { PilotStateResponse } from "../api/types";
import { verdictDisplayLabel } from "../lib/statsMath";

interface Props {
  data: PilotStateResponse;
  busyAction: string | null;
  onApprove: (decisionId: number) => void;
  onReject: (decisionId: number) => void;
}

export function DecisionGateCard({ data, busyAction, onApprove, onReject }: Props) {
  const { evaluation, pending_decision: pending, latest_decision: latest } = data;
  const verdict = pending ? pending.policy_verdict : evaluation.verdict;

  const isBreach = verdict === "BREACH_PROPOSED_ROLLBACK";
  const isPromote = verdict === "PROPOSE_PROMOTE";

  const gateClass = isBreach
    ? "m3-gate m3-gate--breach"
    : isPromote
      ? "m3-gate m3-gate--promote"
      : "m3-gate";

  const pillClass = isBreach
    ? "m3-chip m3-chip--error"
    : isPromote
      ? "m3-chip m3-chip--healthy"
      : "m3-chip m3-chip--warning";

  const activeBrief = pending?.brief ?? {
    headline:
      verdict === "HOLD_NOISY_CI"
        ? "Promotion locked — interval crosses 0%"
        : verdict === "HOLD_SRM_ALERT"
          ? "Experiment paused for traffic check"
          : "All checks nominal",
    explanation: evaluation.reason,
    impact_summary: "Current Flagsmith rollout weights stay unchanged.",
    recommended_action: evaluation.recommended_action,
    confidence_note: "No action required right now.",
    generated_by: "deterministic_template",
  };

  return (
    <aside className={gateClass} aria-labelledby="gate-heading" aria-live="polite">
      <div className="m3-card-head" style={{ marginBottom: 0 }}>
        <div>
          <h2 id="gate-heading" className="m3-card-title">
            Decision approval gate
          </h2>
          <p className="m3-card-subtitle">Human click required before any Flagsmith change</p>
        </div>
        <span className={pillClass} data-testid="verdict-pill" data-verdict={verdict}>
          {verdictDisplayLabel(verdict)}
        </span>
      </div>

      <div className="m3-brief-surface">
        <h3 className="m3-brief-title" data-testid="brief-headline">
          {activeBrief.headline}
        </h3>
        <p className="m3-brief-copy">{activeBrief.explanation}</p>
        <p className="m3-brief-copy" style={{ fontWeight: 500 }}>
          {activeBrief.impact_summary}
        </p>
      </div>

      {pending?.state === "EXECUTION_FAILED" && (
        <div className="m3-banner m3-banner--error" role="alert">
          <div style={{ fontSize: 13 }}>
            <strong>Flagsmith update failed:</strong> {pending.execution_error}
          </div>
        </div>
      )}

      <div className="m3-gate-actions">
        {pending ? (
          <>
            <button
              type="button"
              className={
                pending.recommended_action === "ROLLBACK_TO_CONTROL"
                  ? "m3-btn m3-btn--danger"
                  : "m3-btn m3-btn--filled"
              }
              disabled={busyAction !== null}
              onClick={() => onApprove(pending.id)}
              data-testid="btn-approve-decision"
            >
              {busyAction === `approve-${pending.id}`
                ? "Applying on Flagsmith..."
                : pending.recommended_action === "ROLLBACK_TO_CONTROL"
                  ? "Approve Rollback to Control"
                  : "Approve Winner Rollout"}
            </button>
            <button
              type="button"
              className="m3-btn m3-btn--text"
              disabled={busyAction !== null}
              onClick={() => onReject(pending.id)}
              data-testid="btn-reject-decision"
            >
              Dismiss
            </button>
          </>
        ) : (
          <button
            type="button"
            className="m3-btn"
            disabled
            aria-disabled="true"
            data-testid="btn-promotion-locked"
          >
            {evaluation.ci_locked ? "Promotion locked until CI clears 0%" : "No pending changes"}
          </button>
        )}
      </div>

      {pending && pending.api_diff && (
        <details className="m3-details">
          <summary>View Flagsmith API request diff</summary>
          <pre className="m3-code-pre" data-testid="api-diff-preview">
            {JSON.stringify(pending.api_diff, null, 2)}
          </pre>
        </details>
      )}

      {latest && latest.state === "EXECUTED" && (
        <div className="m3-brief-surface" data-testid="latest-executed-receipt">
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
            <span className="m3-chip m3-chip--healthy">Executed</span>
            <span style={{ fontSize: 12, color: "var(--md-text-muted)" }}>
              Approved by {latest.approved_by}
            </span>
          </div>
          <span style={{ fontSize: 13 }}>
            {latest.brief.headline} — Flagsmith is now <strong>{data.experiment.status}</strong>.
          </span>
        </div>
      )}
    </aside>
  );
}
