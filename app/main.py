"""FastAPI application factory, lifespan wiring, and static Mission Control SPA mount."""

from __future__ import annotations

import argparse
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.adapters.flagsmith_mgmt_real import RealFlagsmithMgmtClient
from app.adapters.flagsmith_sdk_real import RealFlagsmithSDKAdapter
from app.adapters.llm_real import RealLLMClient
from app.adapters.offline_fallback import OfflineFlagEvaluator, OfflineFlagsmithControl
from app.adapters.ports import FlagEvaluatorPort, FlagsmithControlPort
from app.config import Settings, get_settings
from app.pilot.executor import HumanDecisionExecutor
from app.pilot.router import router as pilot_router
from app.pilot.sentinel import SentinelWorker
from app.storage.sqlite import SQLiteStore
from app.target.pipeline import InvoiceExtractionPipeline
from app.target.router import SlidingWindowRateLimiter
from app.target.router import router as target_router

STATIC_DIR = Path(__file__).resolve().parent / "static"


def create_app(
    *,
    settings: Settings | None = None,
    flag_evaluator: FlagEvaluatorPort | None = None,
    mgmt_client: FlagsmithControlPort | None = None,
    start_background_sentinel: bool = True,
) -> FastAPI:
    """Create configured GuardrailPilot FastAPI app with explicit DI hooks for tests."""
    cfg = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        cfg.resolve_db_path()
        store = SQLiteStore(cfg.pilot_db_path)
        llm_client = RealLLMClient(
            base_url=cfg.llm_base_url,
            model=cfg.llm_model,
            api_key=cfg.llm_api_key,
            timeout_seconds=cfg.llm_timeout_seconds,
        )

        # Build Flagsmith adapters cleanly: live by default, explicit --offline-fallback only
        mgmt: FlagsmithControlPort
        evaluator: FlagEvaluatorPort
        if flag_evaluator is not None and mgmt_client is not None:
            evaluator = flag_evaluator
            mgmt = mgmt_client
        elif cfg.pilot_offline_fallback:
            offline_ctrl = OfflineFlagsmithControl()
            mgmt = mgmt_client or offline_ctrl
            evaluator = flag_evaluator or OfflineFlagEvaluator(
                offline_doc_path=cfg.flagsmith_offline_env_path,
                control_state=offline_ctrl,
            )
        else:
            if not cfg.has_real_flagsmith_keys:
                raise RuntimeError(
                    "Live Flagsmith keys missing! Run `uv run python -m scripts.bootstrap` first, "
                    "or pass `--offline-fallback` / `PILOT_OFFLINE_FALLBACK=true` explicitly."
                )
            evaluator = flag_evaluator or RealFlagsmithSDKAdapter(
                server_key=cfg.flagsmith_server_key,
                api_url=cfg.flagsmith_api_url,
                events_url=cfg.flagsmith_events_url,
                refresh_interval_seconds=cfg.flagsmith_sdk_refresh_seconds,
                event_buffer_items=cfg.flagsmith_event_buffer_items,
                offline_doc_path=cfg.flagsmith_offline_env_path,
            )
            mgmt = mgmt_client or RealFlagsmithMgmtClient(
                base_url=cfg.flagsmith_mgmt_api_url,
                api_key=cfg.flagsmith_api_key,
                store=store,
                refresh_cooldown_seconds=cfg.flagsmith_refresh_cooldown_seconds,
            )

        pipeline = InvoiceExtractionPipeline(llm_client=llm_client)
        sentinel = SentinelWorker(
            settings=cfg,
            store=store,
            mgmt=mgmt,
            llm_client=llm_client,
        )
        executor = HumanDecisionExecutor(
            settings=cfg,
            store=store,
            mgmt=mgmt,
            sentinel=sentinel,
        )

        app.state.settings = cfg
        app.state.store = store
        app.state.llm_client = llm_client
        app.state.flag_evaluator = evaluator
        app.state.mgmt = mgmt
        app.state.pipeline = pipeline
        app.state.sentinel = sentinel
        app.state.executor = executor
        app.state.rate_limiter = SlidingWindowRateLimiter(cfg.crowd_rate_limit_rpm)

        if start_background_sentinel:
            sentinel.start()

        try:
            yield
        finally:
            await sentinel.stop()
            evaluator.flush_and_close()
            if hasattr(mgmt, "aclose"):
                await mgmt.aclose()  # type: ignore[attr-defined]
            await llm_client.aclose()
            store.close()

    app = FastAPI(
        title="GuardrailPilot — Flagsmith Experiment Safety Watchdog",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.include_router(target_router)
    app.include_router(pilot_router)

    assets_dir = STATIC_DIR / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/", include_in_schema=False)
    async def serve_spa_root() -> Any:
        index_file = STATIC_DIR / "index.html"
        if index_file.exists():
            return FileResponse(str(index_file))
        return JSONResponse(
            {
                "service": "GuardrailPilot API",
                "message": "Frontend not yet compiled into app/static/. Run `npm run build` in frontend/.",
                "docs": "/docs",
                "health": "/api/health",
            }
        )

    return app


app = create_app()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run GuardrailPilot web server.")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--offline-fallback", action="store_true")
    args = parser.parse_args(argv)

    if args.offline_fallback:
        os.environ["PILOT_OFFLINE_FALLBACK"] = "true"
        get_settings.cache_clear()

    uvicorn.run(
        create_app(settings=get_settings()),
        host=args.host,
        port=args.port,
        log_level="info",
    )


if __name__ == "__main__":
    main()
