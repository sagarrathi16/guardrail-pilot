"""Corpus traffic generator running clean baseline (210+) and messy stress invoices through /api/target/extract."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import httpx

_FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"


def load_corpus_fixtures() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Load clean canonical and dirty production invoice corpora."""
    clean = json.loads((_FIXTURES_DIR / "invoices_clean.json").read_text(encoding="utf-8"))
    messy = json.loads((_FIXTURES_DIR / "invoices_messy.json").read_text(encoding="utf-8"))
    return clean, messy


async def run_corpus(
    *,
    client: httpx.AsyncClient,
    phase: str = "baseline",
    count: int | None = None,
    messy_ratio: float | None = None,
    concurrency: int = 8,
    seed: int = 42,
) -> dict[str, Any]:
    """Send real extraction HTTP calls across persistent user IDs and return observed metrics."""
    clean_docs, messy_docs = load_corpus_fixtures()
    rng = random.Random(seed)

    if phase == "baseline":
        total = count or 210
        ratio = 0.01 if messy_ratio is None else messy_ratio
        id_prefix = "corpus-user"
        source_tag = "corpus_baseline"
    elif phase == "stress":
        total = count or 45
        ratio = 0.72 if messy_ratio is None else messy_ratio
        id_prefix = "stress-user"
        source_tag = "corpus_stress"
    else:
        raise ValueError(f"Unsupported corpus phase: {phase!r}")

    sem = asyncio.Semaphore(max(1, concurrency))
    results: list[dict[str, Any]] = []

    async def send_one(idx: int) -> None:
        user_id = f"{id_prefix}-{idx + 1:03d}"
        use_messy = rng.random() < ratio
        if use_messy:
            doc = messy_docs[idx % len(messy_docs)]
            invoice_text = str(doc["text"])
        else:
            doc = dict(clean_docs[idx % len(clean_docs)])
            doc["invoice_id"] = f"INV-{1000 + idx}"
            invoice_text = json.dumps(doc)

        payload = {
            "user_id": user_id,
            "invoice_text": invoice_text,
            "source_tag": source_tag,
        }
        async with sem:
            resp = await client.post("/api/target/extract", json=payload)
        try:
            body = resp.json()
        except ValueError:
            body = {"raw": resp.text[:200]}

        detail = body.get("detail") if isinstance(body, dict) and isinstance(body.get("detail"), dict) else body
        results.append(
            {
                "status": resp.status_code,
                "variant": str((detail or {}).get("variant") or "unknown"),
                "flag_source": str((detail or {}).get("flag_source") or "unknown"),
                "latency_ms": float((detail or {}).get("latency_ms") or 0.0),
                "error_type": (detail or {}).get("error_type"),
            }
        )

    await asyncio.gather(*(send_one(i) for i in range(total)))

    ok_200 = sum(1 for r in results if r["status"] == 200)
    err_4xx_5xx = sum(1 for r in results if r["status"] >= 400)
    per_variant = Counter(r["variant"] for r in results)
    per_variant_errors = Counter(r["variant"] for r in results if r["status"] >= 400)
    sources = Counter(r["flag_source"] for r in results)
    latencies = sorted(r["latency_ms"] for r in results)
    p95 = latencies[min(len(latencies) - 1, max(0, math.ceil(0.95 * len(latencies)) - 1))] if latencies else 0.0

    return {
        "phase": phase,
        "total_sent": total,
        "messy_ratio": ratio,
        "ok_200": ok_200,
        "errors": err_4xx_5xx,
        "per_variant_counts": dict(per_variant),
        "per_variant_errors": dict(per_variant_errors),
        "flag_sources": dict(sources),
        "p95_latency_ms": round(p95, 2),
    }


async def _run_cli(args: argparse.Namespace) -> dict[str, Any]:
    async with httpx.AsyncClient(
        base_url=args.target_url.rstrip("/"),
        timeout=httpx.Timeout(30.0),
    ) as client:
        return await run_corpus(
            client=client,
            phase=args.phase,
            count=args.count,
            messy_ratio=args.messy_ratio,
            concurrency=args.concurrency,
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run GuardrailPilot invoice corpus traffic.")
    parser.add_argument("--phase", choices=["baseline", "stress"], default="baseline")
    parser.add_argument("--count", type=int, default=None)
    parser.add_argument("--messy-ratio", type=float, default=None)
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--target-url", default="http://127.0.0.1:8080")
    args = parser.parse_args(argv)

    summary = asyncio.run(_run_cli(args))
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
