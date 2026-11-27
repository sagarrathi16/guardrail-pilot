import { useCallback, useEffect, useState } from "react";
import {
  ApiClientError,
  approveDecision,
  fetchPilotState,
  rejectDecision,
  resetStage,
  triggerCorpusRun,
} from "./api/client";
import type { PilotStateResponse } from "./api/types";
import { AuditAndDeleteTestPanel } from "./components/AuditAndDeleteTestPanel";
import { CrowdLabPanel } from "./components/CrowdLabPanel";
import { DecisionGateCard } from "./components/DecisionGateCard";
import { GuardrailThresholdChart } from "./components/GuardrailThresholdChart";
import { StatsigHonestyPanel } from "./components/StatsigHonestyPanel";
import { TopDiagnosticsBar } from "./components/TopDiagnosticsBar";
import { classifyUiState, formatPct, variantDisplayName } from "./lib/statsMath";

function readInitialTheme(): "light" | "dark" {
  const attr = document.documentElement.getAttribute("data-theme");
  return attr === "dark" ? "dark" : "light";
}

export function App() {
  const [data, setData] = useState<PilotStateResponse | null>(null);
  const [initialized, setInitialized] = useState(false);
  const [loading, setLoading] = useState(true);
  const [retrying, setRetrying] = useState(false);
  const [errorStatus, setErrorStatus] = useState<number | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<"lab" | "audit">("lab");
  const [theme, setTheme] = useState<"light" | "dark">(readInitialTheme);

  const handleToggleTheme = useCallback(() => {
    setTheme((prev) => {
      const next = prev === "light" ? "dark" : "light";
      document.documentElement.setAttribute("data-theme", next);
      try {
        localStorage.setItem("gp-theme", next);
      } catch {
        // Ignore private browsing storage restriction
      }
      return next;
    });
  }, []);

  const refreshState = useCallback(async (isRetry = false) => {
    if (isRetry) setRetrying(true);
    try {
      const next = await fetchPilotState();
      setData(next);
      setErrorMessage(null);
      setErrorStatus(null);
    } catch (err) {
      if (err instanceof ApiClientError) {
        setErrorStatus(err.status);
        setErrorMessage(err.message);
      } else {
        setErrorStatus(null);
        setErrorMessage(err instanceof Error ? err.message : "Failed connecting to backend");
      }
    } finally {
      setInitialized(true);
      setLoading(false);
      setRetrying(false);
    }
  }, []);

  useEffect(() => {
    void refreshState(false);
    const id = window.setInterval(() => {
      void refreshState(false);
    }, 2000);
    return () => window.clearInterval(id);
  }, [refreshState]);

  async function runAction(actionKey: string, fn: () => Promise<unknown>) {
    setBusyAction(actionKey);
    try {
      await fn();
      await refreshState(false);
    } catch (err) {
      if (err instanceof ApiClientError) {
        setErrorStatus(err.status);
        setErrorMessage(err.message);
      } else {
        setErrorMessage(String(err));
      }
      await refreshState(false);
    } finally {
      setBusyAction(null);
    }
  }

  const uiState = classifyUiState({
    initialized,
    loading,
    retrying,
    errorStatus,
    errorMessage,
    data,
  });

  function handleTabKeyDown(e: React.KeyboardEvent<HTMLDivElement>) {
    if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
      e.preventDefault();
      setActiveTab((prev) => (prev === "lab" ? "audit" : "lab"));
    }
  }

  // Calm 3-number overview metrics for instant readability
  const worstTreatment = data
    ? Object.values(data.telemetry.variants)
        .filter((v) => v.variant !== "control")
        .sort((a, b) => b.error_rate - a.error_rate)[0]
    : undefined;

  return (
    <div className="m3-app">
      <TopDiagnosticsBar
        data={data}
        busyAction={busyAction}
        theme={theme}
        onToggleTheme={handleToggleTheme}
        onRunBaseline={() => void runAction("baseline", () => triggerCorpusRun("baseline", 210))}
        onRunStress={() => void runAction("stress", () => triggerCorpusRun("stress", 75))}
        onResetStage={() => void runAction("reset", () => resetStage(true))}
      />

      <main className="m3-main">
        {(uiState === "INITIAL" || uiState === "LOADING" || uiState === "RETRY") && (
          <div className="m3-banner" role="status" data-testid="ui-state-banner">
            <span>
              {uiState === "RETRY"
                ? "Reconnecting to GuardrailPilot..."
                : "Connecting to GuardrailPilot and Flagsmith..."}
            </span>
          </div>
        )}

        {uiState === "PERMISSION_DENIED" && (
          <div className="m3-banner m3-banner--error" role="alert" data-testid="ui-state-banner">
            <div>
              <strong>Access denied ({errorStatus}):</strong> Check your Flagsmith API keys in `.env`.
            </div>
            <button type="button" className="m3-btn" onClick={() => void refreshState(true)}>
              Retry
            </button>
          </div>
        )}

        {uiState === "ERROR" && (
          <div className="m3-banner m3-banner--error" role="alert" data-testid="ui-state-banner">
            <div>
              <strong>Connection error:</strong> {errorMessage}
            </div>
            <button type="button" className="m3-btn" onClick={() => void refreshState(true)}>
              Retry
            </button>
          </div>
        )}

        {uiState === "EMPTY" && data && (
          <div className="m3-banner" data-testid="ui-state-banner">
            <div>
              <strong>Ready for traffic:</strong> Flagsmith experiment is active with 0 requests
              recorded so far.
            </div>
            <button
              type="button"
              className="m3-btn m3-btn--filled"
              disabled={busyAction !== null}
              onClick={() => void runAction("baseline", () => triggerCorpusRun("baseline", 210))}
            >
              Start 210 baseline run
            </button>
          </div>
        )}

        {data && data.experiment.status === "completed" && (
          <div className="m3-banner" data-testid="completed-state-banner">
            <div>
              <strong>Previous experiment completed:</strong> Flagsmith is sending 100% of traffic
              to the shipped winner instead of testing variants. Restart to begin a fresh A/B test.
            </div>
            <button
              type="button"
              className="m3-btn m3-btn--filled"
              disabled={busyAction !== null}
              onClick={() => void runAction("reset", () => resetStage(true))}
            >
              Start fresh experiment
            </button>
          </div>
        )}

        {data && (
          <>
            <section className="m3-kpi-strip" aria-label="Experiment health overview">
              <div className="m3-kpi-card">
                <span className="m3-kpi-label">Peak treatment error rate</span>
                <span
                  className="m3-kpi-value num-sans"
                  style={{
                    color:
                      data.telemetry.breaching_variants.length > 0
                        ? "var(--md-error)"
                        : "var(--md-text)",
                  }}
                >
                  {worstTreatment ? formatPct(worstTreatment.error_rate) : "0.0%"}
                </span>
                <span className="m3-kpi-note">
                  {worstTreatment
                    ? `${variantDisplayName(worstTreatment.variant)} (${worstTreatment.error_count}/${worstTreatment.total_requests} failed)`
                    : "5.0% safety threshold"}
                </span>
              </div>

              <div className="m3-kpi-card">
                <span className="m3-kpi-label">Confidence &amp; promotion gate</span>
                <span className="m3-kpi-value num-sans">
                  {data.bayesian.win_probability !== null
                    ? formatPct(data.bayesian.win_probability)
                    : "Collecting"}
                </span>
                <span className="m3-kpi-note">
                  {data.bayesian.winning_variant
                    ? `${variantDisplayName(data.bayesian.winning_variant)} · ${
                        data.evaluation.ci_locked ? "Locked (CI ≤ 0%)" : "Statistically clear"
                      }`
                    : "Minimum 50 users/arm required"}
                </span>
              </div>

              <div className="m3-kpi-card">
                <span className="m3-kpi-label">Requests monitored</span>
                <span className="m3-kpi-value num-sans">{data.telemetry.total_requests}</span>
                <span className="m3-kpi-note">
                  {data.experiment.status === "paused"
                    ? "100% routed safely to control"
                    : "Active 34% / 33% / 33% Flagsmith split"}
                </span>
              </div>
            </section>

            <div className="m3-workspace-grid">
              <div className="m3-stack">
                <GuardrailThresholdChart
                  telemetry={data.telemetry}
                  allocations={data.experiment.allocations}
                  thresholds={data.thresholds}
                />
                <StatsigHonestyPanel
                  bayesian={data.bayesian}
                  telemetry={data.telemetry}
                  thresholds={data.thresholds}
                />
              </div>

              <DecisionGateCard
                data={data}
                busyAction={busyAction}
                onApprove={(id) => void runAction(`approve-${id}`, () => approveDecision(id))}
                onReject={(id) => void runAction(`reject-${id}`, () => rejectDecision(id))}
              />
            </div>

            <section className="m3-card" aria-label="Interactive test lab and audit history">
              <div
                className="m3-segmented"
                role="tablist"
                aria-label="Workspace detail views"
                onKeyDown={handleTabKeyDown}
              >
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeTab === "lab"}
                  aria-controls="panel-crowd-lab"
                  id="tab-crowd-lab"
                  className="m3-seg-btn"
                  onClick={() => setActiveTab("lab")}
                >
                  Interactive test lab
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeTab === "audit"}
                  aria-controls="panel-audit-log"
                  id="tab-audit-log"
                  className="m3-seg-btn"
                  onClick={() => setActiveTab("audit")}
                >
                  Audit &amp; Flagsmith status ({data.audit_logs.length})
                </button>
              </div>

              {activeTab === "lab" ? (
                <div id="panel-crowd-lab" role="tabpanel" aria-labelledby="tab-crowd-lab">
                  <CrowdLabPanel
                    recentEvents={data.recent_events}
                    onTelemetryUpdated={() => refreshState(false)}
                  />
                </div>
              ) : (
                <div id="panel-audit-log" role="tabpanel" aria-labelledby="tab-audit-log">
                  <AuditAndDeleteTestPanel
                    health={data.flagsmith_health}
                    extractorMode={data.extractor_mode}
                    auditLogs={data.audit_logs}
                  />
                </div>
              )}
            </section>
          </>
        )}
      </main>
    </div>
  );
}
