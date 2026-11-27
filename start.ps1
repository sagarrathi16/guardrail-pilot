param(
    [int]$Port = 8080,
    [switch]$OfflineFallback,
    [switch]$RebuildFrontend
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

Write-Host "=== GuardrailPilot Launcher ===" -ForegroundColor Cyan

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Error "uv is required (https://docs.astral.sh/uv/). Please install uv first."
}

uv sync --extra dev
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$StaticIndex = Join-Path $Root "app\static\index.html"
if ($RebuildFrontend -or -not (Test-Path $StaticIndex)) {
    Write-Host "Building Mission Control frontend into app/static/..." -ForegroundColor Cyan
    Push-Location (Join-Path $Root "frontend")
    npm install
    if ($LASTEXITCODE -ne 0) { Pop-Location; exit $LASTEXITCODE }
    npm run build
    if ($LASTEXITCODE -ne 0) { Pop-Location; exit $LASTEXITCODE }
    Pop-Location
}

if ($OfflineFallback) {
    Write-Host "Starting GuardrailPilot in explicit OFFLINE FALLBACK mode on http://localhost:$Port" -ForegroundColor Yellow
    uv run python -m app.main --offline-fallback --port $Port
    exit $LASTEXITCODE
}

Write-Host "Starting local OSS Flagsmith containers (Docker Compose)..." -ForegroundColor Cyan
Push-Location (Join-Path $Root "deploy\flagsmith")
docker compose up -d
if ($LASTEXITCODE -ne 0) { Pop-Location; exit $LASTEXITCODE }
Pop-Location

$Ready = $false
for ($i = 0; $i -lt 45; $i++) {
    try {
        $resp = Invoke-WebRequest -UseBasicParsing -Uri "http://localhost:8000/health/liveness/" -TimeoutSec 3
        if ($resp.StatusCode -eq 200) {
            $Ready = $true
            break
        }
    } catch {
        Start-Sleep -Seconds 2
    }
}
if (-not $Ready) {
    Write-Error "Flagsmith OSS container did not become ready at http://localhost:8000 within 90s."
}

Write-Host "Bootstrapping Flagsmith organization, warehouse, MV feature & active experiment..." -ForegroundColor Cyan
uv run python -m scripts.bootstrap
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "GuardrailPilot live on http://localhost:$Port (Flagsmith UI on http://localhost:8000)" -ForegroundColor Green
uv run uvicorn app.main:app --host 0.0.0.0 --port $Port
