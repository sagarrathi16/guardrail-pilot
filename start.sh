#!/usr/bin/env bash
set -euo pipefail

PORT="${PORT:-8080}"
OFFLINE_FALLBACK="false"
REBUILD_FRONTEND="false"

for arg in "$@"; do
  case "$arg" in
    --offline-fallback) OFFLINE_FALLBACK="true" ;;
    --rebuild-frontend) REBUILD_FRONTEND="true" ;;
    --port=*) PORT="${arg#*=}" ;;
  esac
done

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

echo "=== GuardrailPilot Launcher ==="
uv sync --extra dev

if [[ "$REBUILD_FRONTEND" == "true" || ! -f "$ROOT_DIR/app/static/index.html" ]]; then
  echo "Building Mission Control frontend into app/static/..."
  (cd "$ROOT_DIR/frontend" && npm install && npm run build)
fi

if [[ "$OFFLINE_FALLBACK" == "true" ]]; then
  echo "Starting GuardrailPilot in explicit OFFLINE FALLBACK mode on http://localhost:${PORT}"
  exec uv run python -m app.main --offline-fallback --port "$PORT"
fi

echo "Starting local OSS Flagsmith containers (Docker Compose)..."
(cd "$ROOT_DIR/deploy/flagsmith" && docker compose up -d)

for i in $(seq 1 45); do
  if curl -fsS "http://localhost:8000/health/liveness/" >/dev/null 2>&1; then
    break
  fi
  if [[ "$i" -eq 45 ]]; then
    echo "Flagsmith OSS container did not respond at http://localhost:8000 within 90s." >&2
    exit 1
  fi
  sleep 2
done

echo "Bootstrapping Flagsmith organization, warehouse, MV feature & active experiment..."
uv run python -m scripts.bootstrap

echo "GuardrailPilot live on http://localhost:${PORT} (Flagsmith UI on http://localhost:8000)"
exec uv run uvicorn app.main:app --host 0.0.0.0 --port "$PORT"
