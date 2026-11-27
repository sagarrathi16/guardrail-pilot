import type { PilotStateResponse } from "../api/types";

interface Props {
  data: PilotStateResponse | null;
  busyAction: string | null;
  theme: "light" | "dark";
  onToggleTheme: () => void;
  onRunBaseline: () => void;
  onRunStress: () => void;
  onResetStage: () => void;
}

export function TopDiagnosticsBar({
  data,
  busyAction,
  theme,
  onToggleTheme,
  onRunBaseline,
  onRunStress,
  onResetStage,
}: Props) {
  const expStatus = data?.experiment.status ?? "unknown";
  const flagMode = data?.flagsmith_health.mode ?? "connecting";

  const statusChipClass =
    expStatus === "paused"
      ? "m3-chip m3-chip--warning"
      : expStatus === "completed"
        ? "m3-chip m3-chip--primary"
        : expStatus === "running"
          ? "m3-chip m3-chip--healthy"
          : "m3-chip";

  const dotColor =
    expStatus === "running"
      ? "var(--md-success)"
      : expStatus === "paused"
        ? "var(--md-warning)"
        : "var(--md-primary)";

  return (
    <header className="m3-topbar">
      <div className="m3-topbar-inner">
        <div className="m3-brand-group">
          <div className="m3-brand">
            <span className="m3-brand-mark" aria-hidden="true">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.3">
                <path d="M12 2L4 5v6.09c0 5.05 3.41 9.76 8 10.91 4.59-1.15 8-5.86 8-10.91V5l-8-3z" />
                <path d="M9 12l2 2 4-4" />
              </svg>
            </span>
            <span>GuardrailPilot</span>
          </div>

          <span className={statusChipClass} data-testid="exp-status-pill" data-status={expStatus}>
            <span className="m3-status-dot" style={{ backgroundColor: dotColor }} aria-hidden="true" />
            {expStatus === "running"
              ? "Active experiment"
              : expStatus === "paused"
                ? "Paused · Safe fallback"
                : expStatus === "completed"
                  ? "Completed"
                  : "Connecting"}
          </span>

          <span className="m3-chip" data-testid="sdk-source-pill">
            {flagMode === "flagsmith_live"
              ? "Flagsmith Live"
              : flagMode === "flagsmith_offline_doc"
                ? "Offline Snapshot"
                : "Fallback Mode"}
          </span>
        </div>

        <div className="m3-actions" role="group" aria-label="Experiment controls">
          <button
            type="button"
            className="m3-btn m3-btn--tonal"
            disabled={busyAction !== null}
            onClick={onRunBaseline}
            data-testid="btn-run-baseline"
          >
            {busyAction === "baseline" ? "Sending 210..." : "Run baseline (210)"}
          </button>
          <button
            type="button"
            className="m3-btn m3-btn--danger"
            disabled={busyAction !== null}
            onClick={onRunStress}
            data-testid="btn-run-stress"
          >
            {busyAction === "stress" ? "Injecting wave..." : "Inject messy wave"}
          </button>
          <button
            type="button"
            className="m3-btn m3-btn--text"
            disabled={busyAction !== null}
            onClick={onResetStage}
            data-testid="btn-reset-stage"
          >
            {busyAction === "reset" ? "Resetting..." : "Reset"}
          </button>

          <button
            type="button"
            className="m3-icon-btn"
            onClick={onToggleTheme}
            aria-label={theme === "light" ? "Switch to dark theme" : "Switch to light theme"}
            title={theme === "light" ? "Dark mode" : "Light mode"}
            data-testid="btn-theme-toggle"
          >
            {theme === "light" ? (
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z" />
              </svg>
            ) : (
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <circle cx="12" cy="12" r="4" />
                <path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41" />
              </svg>
            )}
          </button>
        </div>
      </div>
    </header>
  );
}
