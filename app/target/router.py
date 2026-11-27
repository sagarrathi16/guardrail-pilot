"""FastAPI router for target AI invoice extraction service."""

from __future__ import annotations

import json
import time
import uuid
from collections import deque
from threading import Lock
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import ValidationError

from app.adapters.llm_real import LLMClientError
from app.target.schemas import ExtractRequest, ExtractResponse

router = APIRouter(prefix="/api/target", tags=["target"])


class SlidingWindowRateLimiter:
    """In-memory per-process RPM limiter protecting crowd showcase sessions."""

    def __init__(self, max_rpm: int) -> None:
        self._max_rpm = max(1, max_rpm)
        self._hits: deque[float] = deque()
        self._lock = Lock()

    def allow(self) -> bool:
        now = time.monotonic()
        cutoff = now - 60.0
        with self._lock:
            while self._hits and self._hits[0] < cutoff:
                self._hits.popleft()
            if len(self._hits) >= self._max_rpm:
                return False
            self._hits.append(now)
            return True


@router.post("/extract", response_model=ExtractResponse)
async def extract_invoice(payload: ExtractRequest, request: Request) -> ExtractResponse:
    """Evaluate Flagsmith variant, run real extraction pipeline, and log telemetry accurately."""
    state = request.app.state
    limiter: SlidingWindowRateLimiter | None = getattr(state, "rate_limiter", None)
    if limiter is not None and payload.source_tag == "live_api" and not limiter.allow():
        raise HTTPException(status_code=429, detail="Showcase rate limit exceeded; retry in a moment.")

    settings = state.settings
    evaluator = state.flag_evaluator
    pipeline = state.pipeline
    store = state.store

    req_id = payload.request_id or f"req-{uuid.uuid4().hex[:12]}"
    decision = evaluator.get_experiment_flag(settings.flagsmith_feature_name, payload.user_id)
    allow_llm = payload.source_tag == "live_api" or bool(settings.llm_use_for_corpus)
    effective_mode = (
        "llm" if (allow_llm and pipeline.extractor_mode == "llm") else "deterministic_structural"
    )

    started = time.perf_counter()
    try:
        result = await pipeline.run(
            invoice_text=payload.invoice_text,
            variant=decision.variant,
            allow_llm=allow_llm,
        )
        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
    except (ValidationError, json.JSONDecodeError, ValueError, KeyError, TypeError, LLMClientError) as exc:
        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        err_type = type(exc).__name__
        err_detail = str(exc)[:300]
        http_status = 502 if isinstance(exc, LLMClientError) else 422

        # Route-level failure capture: guarantees Sentinel measures genuine schema/parse crashes
        store.insert_telemetry(
            request_id=req_id,
            user_id=payload.user_id,
            variant=decision.variant,
            http_status=http_status,
            latency_ms=latency_ms,
            error_type=err_type,
            error_detail=err_detail,
            flag_source=decision.source,
            source_tag=payload.source_tag,
        )
        raise HTTPException(
            status_code=http_status,
            detail={
                "request_id": req_id,
                "user_id": payload.user_id,
                "variant": decision.variant,
                "flag_source": decision.source,
                "extractor_mode": effective_mode,
                "error_type": err_type,
                "message": err_detail,
                "latency_ms": latency_ms,
            },
        ) from exc

    # Success path: record telemetry + emit conversion event to Flagsmith warehouse
    store.insert_telemetry(
        request_id=req_id,
        user_id=payload.user_id,
        variant=decision.variant,
        http_status=200,
        latency_ms=latency_ms,
        error_type=None,
        error_detail=None,
        flag_source=decision.source,
        source_tag=payload.source_tag,
    )
    evaluator.track_event("extraction_succeeded", payload.user_id, value=1.0)

    return ExtractResponse(
        request_id=req_id,
        user_id=payload.user_id,
        variant=decision.variant,
        extractor_mode=result.extractor_mode,
        flag_source=decision.source,
        in_experiment=decision.in_experiment,
        latency_ms=latency_ms,
        extraction=result.extraction,
        raw_preview=result.raw_preview,
    )


@router.post("/sandbox-compare")
async def sandbox_compare_variants(payload: ExtractRequest, request: Request) -> dict[str, Any]:
    """Compare variant_a vs variant_b pipelines cleanly without polluting experiment telemetry."""
    pipeline = request.app.state.pipeline
    outcomes: dict[str, Any] = {}
    for variant in ("control", "variant_a", "variant_b"):
        started = time.perf_counter()
        try:
            res = await pipeline.run(invoice_text=payload.invoice_text, variant=variant)
            outcomes[variant] = {
                "ok": True,
                "latency_ms": round((time.perf_counter() - started) * 1000.0, 2),
                "extractor_mode": res.extractor_mode,
                "extraction": res.extraction.model_dump(mode="json"),
            }
        except (ValidationError, json.JSONDecodeError, ValueError, KeyError, TypeError, LLMClientError) as exc:
            outcomes[variant] = {
                "ok": False,
                "latency_ms": round((time.perf_counter() - started) * 1000.0, 2),
                "extractor_mode": pipeline.extractor_mode,
                "error_type": type(exc).__name__,
                "error": str(exc)[:300],
            }
    return {
        "user_id": payload.user_id,
        "sandbox": True,
        "outcomes": outcomes,
    }
