"""Real extraction pipeline tests proving RT-02 clean baseline vs noisy failure behavior."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from app.adapters.llm_real import RealLLMClient
from app.main import create_app
from app.target.pipeline import InvoiceExtractionPipeline
from tests.conftest import StubFlagEvaluator


async def test_variant_b_succeeds_on_clean_invoices_without_synthetic_throws() -> None:
    """Zero fake stubs: variant_b MUST return valid extraction on clean canonical JSON."""
    clean_docs = json.loads(Path("fixtures/invoices_clean.json").read_text(encoding="utf-8"))
    pipeline = InvoiceExtractionPipeline(llm_client=None)
    assert pipeline.extractor_mode == "deterministic_structural"

    for item in clean_docs[:5]:
        res = await pipeline.run(invoice_text=json.dumps(item), variant="variant_b")
        assert res.extraction.invoice_id == item["invoice_id"]
        assert res.extraction.amount == item["amount"]
        assert res.extraction.currency == item["currency"]


async def test_variant_a_repairs_messy_invoices_while_variant_b_crashes_realistically() -> None:
    """On dirty production invoices, variant_a repairs cleanly whereas unvalidated variant_b raises."""
    messy_docs = json.loads(Path("fixtures/invoices_messy.json").read_text(encoding="utf-8"))
    pipeline = InvoiceExtractionPipeline(llm_client=None)

    for doc in messy_docs:
        repaired = await pipeline.run(invoice_text=doc["text"], variant="variant_a")
        assert repaired.extraction.amount > 0
        assert len(repaired.extraction.currency) == 3
        assert len(repaired.extraction.line_items) >= 1

        try:
            await pipeline.run(invoice_text=doc["text"], variant="variant_b")
            raise AssertionError(f"Expected variant_b fast-parse to reject messy doc: {doc['label']}")
        except Exception as exc:  # noqa: BLE001 - validating distinct real parser exception types
            assert type(exc).__name__ in {
                "JSONDecodeError",
                "ValidationError",
                "ValueError",
                "KeyError",
                "TypeError",
            }


def test_target_route_logs_telemetry_422_and_skips_conversion_event(offline_bundle) -> None:
    """Route-level failure trap writes exact 422 telemetry to SQLite and withholds conversion."""
    stub_eval = StubFlagEvaluator(variant="variant_b", source="test_stub")
    app = create_app(
        settings=offline_bundle.settings,
        flag_evaluator=stub_eval,
        mgmt_client=offline_bundle.control,
        start_background_sentinel=False,
    )
    messy_text = "Invoice INV-9001 from Acme Freight. Total: Rs 1,240.50 approx due next Friday for shipping."

    with TestClient(app) as client:
        resp = client.post(
            "/api/target/extract",
            json={"user_id": "crash-user-1", "invoice_text": messy_text},
        )
        assert resp.status_code == 422
        body = resp.json()["detail"]
        assert body["variant"] == "variant_b"
        assert body["extractor_mode"] == "deterministic_structural"
        assert stub_eval.tracked_events == []

        rows = app.state.store.fetch_recent_telemetry(limit=5)
        assert len(rows) == 1
        assert rows[0]["http_status"] == 422
        assert rows[0]["variant"] == "variant_b"
        assert rows[0]["error_type"] in ("JSONDecodeError", "ValueError")


def test_corpus_source_tag_skips_llm_when_llm_use_for_corpus_false(offline_bundle) -> None:
    """Protects Google AI Studio free tier: corpus bursts stay deterministic while live_api hits LLM."""
    llm_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        llm_calls.append(request.url.path)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "invoice_id": "INV-LLM-1",
                                    "vendor_name": "Gemini Cloud Ltd",
                                    "amount": 500.0,
                                    "currency": "USD",
                                    "due_date": "2026-12-20",
                                    "line_items": ["inference"],
                                }
                            )
                        }
                    }
                ]
            },
        )

    settings = offline_bundle.settings.model_copy(
        update={
            "llm_base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
            "llm_model": "gemini-2.5-flash-lite",
            "llm_api_key": "test-mock-gemini-key-12345",
            "llm_use_for_corpus": False,
        }
    )
    stub_eval = StubFlagEvaluator(variant="variant_a", source="test_stub")
    app = create_app(
        settings=settings,
        flag_evaluator=stub_eval,
        mgmt_client=offline_bundle.control,
        start_background_sentinel=False,
    )
    clean_payload = json.dumps(
        {
            "invoice_id": "INV-1",
            "vendor_name": "Vendor",
            "amount": 100.0,
            "currency": "USD",
            "due_date": "2026-12-20",
            "line_items": ["item"],
        }
    )
    with TestClient(app) as client:
        # Inject mocked HTTP transport onto app.state.llm_client cleanly
        app.state.llm_client = RealLLMClient(
            base_url=settings.llm_base_url,
            model=settings.llm_model,
            api_key=settings.llm_api_key,
            client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )
        app.state.pipeline = InvoiceExtractionPipeline(llm_client=app.state.llm_client)

        corpus_resp = client.post(
            "/api/target/extract",
            json={"user_id": "c-1", "invoice_text": clean_payload, "source_tag": "corpus_baseline"},
        )
        assert corpus_resp.status_code == 200
        assert corpus_resp.json()["extractor_mode"] == "deterministic_structural"
        assert len(llm_calls) == 0

        live_resp = client.post(
            "/api/target/extract",
            json={"user_id": "l-1", "invoice_text": "invoice from Gemini Cloud", "source_tag": "live_api"},
        )
        assert live_resp.status_code == 200
        assert live_resp.json()["extractor_mode"] == "llm"
        assert live_resp.json()["extraction"]["invoice_id"] == "INV-LLM-1"
        assert len(llm_calls) == 1
