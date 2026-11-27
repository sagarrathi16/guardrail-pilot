"""Strict Pydantic models for target invoice extraction service and HTTP requests."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class InvoiceExtraction(BaseModel):
    """Canonical schema that downstream billing/ERP systems require without exceptions."""

    model_config = ConfigDict(extra="forbid")

    invoice_id: str = Field(min_length=2, max_length=64)
    vendor_name: str = Field(min_length=2, max_length=120)
    amount: float = Field(gt=0)
    currency: str = Field(min_length=3, max_length=3)
    due_date: date
    line_items: list[str] = Field(min_length=1)

    @field_validator("currency")
    @classmethod
    def normalize_upper_iso(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) != 3 or not cleaned.isalpha() or cleaned != cleaned.upper():
            raise ValueError(f"Currency must be a 3-letter uppercase ISO code, got {value!r}")
        return cleaned


class ExtractRequest(BaseModel):
    """Inbound payload for /api/target/extract and /api/target/sandbox-compare."""

    user_id: str = Field(min_length=1, max_length=128)
    invoice_text: str = Field(min_length=1, max_length=8000)
    request_id: str | None = Field(default=None, max_length=128)
    source_tag: Literal["live_api", "corpus_baseline", "corpus_stress"] = "live_api"


class ExtractResponse(BaseModel):
    """Structured extraction result returned with Flagsmith assignment attribution."""

    request_id: str
    user_id: str
    variant: str
    extractor_mode: Literal["llm", "deterministic_structural"]
    flag_source: str
    in_experiment: bool
    latency_ms: float
    extraction: InvoiceExtraction
    raw_preview: str
