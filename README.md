# GuardrailPilot — Real-Time Safety Watchdog & Honest Bayesian Decision Gate for Flagsmith Experiments

> Built for **Toggle Wars: The Flagsmith Experimentation Hackathon (Track 02 — AI Agents and Feature Flags)**.

## What Flagsmith Does, What It Misses, and How GuardrailPilot Solves It

**Flagsmith** handles feature delivery, sticky user hashing across multivariate variants, exposure tracking (`$flag_exposure`), conversion event ingestion, and batch Bayesian experiment statistics (`chance_to_win`, `95%` credible intervals, and `srm_p_value`). However, Flagsmith's Bayesian refresh is intentionally batch-oriented (enforcing a 5-minute refresh cooldown and hiding inference under 50 identities/arm and 5 conversions/arm), does not automatically monitor sub-minute application HTTP `422`/`500` schema crashes or `p95` latency spikes, and assumes operators will interpret statistical traps like `94%` win probabilities whose `95%` credible interval still crosses `0%`. **GuardrailPilot** closes those operational and statistical gaps around a live invoice-extraction AI service: a 1-second SQLite WAL Sentinel catches real validation/latency regressions in seconds, enforces strict non-bypassable locks whenever `CI_low <= 0`, `srm_p_value < 0.001`, or Flagsmith sample floors are unmet, synthesizes plain-English Decision Briefs (plus exact REST mutation diffs), and executes Flagsmith's two-step `pause + rollout=0%` recovery or integer-ID winner completion only upon explicit human approval.

---

## Core Architecture & Delete-Test Compliance

1. **Single-Command Runtime Stack (2 Units Total)**:
   - **Local OSS Flagsmith (`:8000`)**: Postgres 15.5 + `flagsmith:latest` API + `flagsmith-task-processor` (`EXPERIMENTATION_ENABLED=true`, `USE_POSTGRES_FOR_ANALYTICS=true`).
   - **GuardrailPilot + Target AI Service (`:8080`)**: FastAPI backend serving both `/api/target/*` (real multi-variant invoice extractor) and `/api/pilot/*` (Sentinel, Bayesian Policy Engine, Decision Briefer, HITL Executor, SQLite WAL Telemetry) plus the compiled React Mission Control UI from `app/static/`.
2. **Real Behavior — Zero Fake Simulation Loops**:
   - **`variant_a` (Schema-Repaired Pipeline)**: Strips markdown fences/trailing prose, normalizes currency tokens (`Rs`, `₹`, `$`, `€`, `£`), removes thousand commas and `"approx"`, resolves relative dates (`next Friday`, `in 14 days`, `Net 15`), and validates against strict `InvoiceExtraction` Pydantic contracts.
   - **`variant_b` (Unvalidated Fast-Parse Pipeline)**: Runs canonical `json.loads()` and strict key mapping with zero repair logic. Passes clean canonical JSON (`invoices_clean.json`) cleanly, and fails authentically (`JSONDecodeError` / `ValidationError` / `KeyError` / `ValueError`) on noisy production invoices (`invoices_messy.json`), trapped at `/api/target/extract` before emitting HTTP `422` and skipping `extraction_succeeded` conversion events.
   - **Transparent Mode Disclosure**: Always announces `extractor_mode: "deterministic_structural"` when `LLM_API_KEY` is unset (switches cleanly to `"llm"` when any OpenAI-compatible/Gemini/OpenRouter key is provided in `.env`) and announces Flagsmith source (`flagsmith_live` vs `flagsmith_offline_doc` vs `default_fallback`) in `/api/health` and UI header diagnostics.
3. **Production Flagsmith Safety Engineering**:
   - **Two-Step Recovery (`RT-01`)**: `POST .../pause/` leaves rollout overrides active; GuardrailPilot always chains `POST .../pause/` + `PATCH .../rollout/` (`rollout_percentage: 0.0`, `mv` options `0.0`, `feature_state_value: {"type":"string","value":"control"}`) + `GET .../experiments/{id}/` verification.
   - **Integer MV Promotion (`FRT-01`)**: `POST .../complete/` transmits integer `rollout_variant` ID resolved directly from Flagsmith's `feature.multivariate_options`.
   - **Keyed MV Options & `/api/` Events Path**: `scripts/bootstrap.py` creates `variant_a`/`variant_b` through `/mv-options/` so `key` is writable, and configures `events_api_url=http://localhost:8000/api/` (`max_buffer_items=500` + explicit flush).
   - **305s Persistent Cooldown Lock**: Persists `last_results_refresh_epoch` in SQLite `runtime_state` across process restarts so `results/refresh/` never hammers Flagsmith's 5-minute throttle.
   - **Fail-Closed HITL Gate**: Sentinel never triggers write calls on Flagsmith. Upstream Flagsmith HTTP failures transition pending actions cleanly to `EXECUTION_FAILED` for safe retry.

---

## Quickstart (1 Command)

### Option A — Live OSS Flagsmith Stack (Recommended)
Prerequisites: **Docker Desktop**, **uv**, **Node.js >= 20** (only if rebuilding frontend assets).

```powershell
# Windows PowerShell
.\start.ps1
```

```bash
# macOS / Linux
chmod +x start.sh
./start.sh
```

`start.ps1` / `start.sh` automatically boots Flagsmith OSS on `http://localhost:8000`, runs idempotent provisioning (`scripts/bootstrap.py`) writing `.env` cleanly without overwriting any existing `LLM_API_KEY`, and serves **GuardrailPilot Mission Control** at **`http://localhost:8080`**.

To enable real LLM extraction in the interactive Crowd Lab and LLM-synthesized Decision Briefs using **Google AI Studio Free Tier (`$0.00`, `gemini-3.5-flash-lite`)**, paste your Google AI Studio key into `.env` (`LLM_BASE_URL` and `LLM_MODEL` are already preconfigured):
```env
LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai
LLM_MODEL=gemini-3.5-flash-lite
LLM_API_KEY=your_google_ai_studio_key
LLM_USE_FOR_CORPUS=false
```
Keeping `LLM_USE_FOR_CORPUS=false` ensures bulk 210-doc corpus bursts never hit Google AI Studio's free RPM limit while live Decision Briefs and single interactive requests call Gemini natively.

### Option B — Isolated Offline Document Fallback
For offline unit inspection without Docker (`flagsmith_offline_doc` sourced strictly from `fixtures/offline_environment.json` and announced explicitly in the UI):

```powershell
.\start.ps1 -OfflineFallback
```
```bash
./start.sh --offline-fallback
```

---

## Walkthrough Inside Mission Control (`http://localhost:8080`)

1. **Baseline Run (`Run Baseline (210)`)**: Sends 210 clean canonical invoices through real Flagsmith local evaluation (`34% control / 33% variant_a / 33% variant_b`) and flushes `$flag_exposure` + `extraction_succeeded` events to Flagsmith Postgres. Observe Flagsmith Bayesian win probabilities, `95%` credible interval whiskers centered on `0%`, and `SRM` Chi-squared pass. Notice promotion remains strictly **locked** whenever `CI_low <= 0%`.
2. **Messy Traffic Breach (`Inject Messy Wave`)**: Sends 75 noisy invoices (`Rs 1,240.50 approx due next Friday`, markdown fences, alias keys). Within seconds, `variant_b` spikes past the `5.0%` guardrail line in the **Real-Time Guardrail Telemetry Window** while `variant_a` repairs cleanly (`0%` error rate). Sentinel creates `BREACH_PROPOSED_ROLLBACK` without mutating Flagsmith.
3. **Human Approval & <=2s Recovery**: Inspect the plain-English **Decision Brief** and **Flagsmith REST Mutation Diff**, then click **`Approve Rollback to Control`**. Flagsmith immediately transitions to `PAUSED`, `variant_b` allocation drops to `0%`, SDK refreshes within `2s`, and subsequent customer traffic recovers cleanly to `control`.
4. **Interactive Crowd Lab & Audit Trail**: Test any custom invoice payload live via Flagsmith or compare `control`, `variant_a`, and `variant_b` side-by-side (`Sandbox Compare`), then inspect the immutable REST **Audit Log & Delete-Test Proof** tab.

---

## Verification Commands

```powershell
# Backend offline unit & policy tests (32 tests)
uv run pytest -m "not live" -v

# Live Flagsmith OSS integration test (requires running Flagsmith on :8000 + .env)
uv run pytest -m live -v

# Python linter
uv run ruff check app scripts tests

# Frontend typecheck, build, and Vitest unit tests
cd frontend && npm run build && npm test

# Playwright end-to-end test (requires server running on :8080)
cd frontend && npx playwright test
```

## License

MIT License — see [LICENSE](LICENSE).
