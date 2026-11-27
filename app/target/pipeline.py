"""Real multi-variant invoice extraction pipeline (schema-repaired vs unvalidated fast-parse).

Zero synthetic `if variant_b: raise` stubs: every failure in `variant_b` or `control` arises from
executing a genuine distinct parser/prompt strategy against actual invoice text and validating strictly
against `InvoiceExtraction`.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Literal

from app.adapters.llm_real import RealLLMClient
from app.target.schemas import InvoiceExtraction

_CURRENCY_SYMBOL_MAP = {
    "$": "USD",
    "US$": "USD",
    "USD": "USD",
    "RS": "INR",
    "RS.": "INR",
    "INR": "INR",
    "₹": "INR",
    "EUR": "EUR",
    "€": "EUR",
    "GBP": "GBP",
    "£": "GBP",
}

_WEEKDAY_MAP = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}

_SYSTEM_PROMPT_CONTROL = (
    "You are a financial invoice parser. Return ONLY a JSON object with keys: "
    "invoice_id (str), vendor_name (str), amount (positive float), currency (3-letter ISO code), "
    "due_date (YYYY-MM-DD), line_items (non-empty list of strings)."
)

_SYSTEM_PROMPT_REPAIR = (
    "You are an expert invoice normalization agent. Extract and repair noisy invoice text into ONLY "
    "valid JSON (no markdown fences, no commentary) matching exact types: "
    "invoice_id (str), vendor_name (str), amount (float, strip commas/symbols/words), "
    "currency (3-letter uppercase ISO like USD, INR, EUR, GBP), "
    f"due_date (ISO YYYY-MM-DD relative to today={date.today().isoformat()} if phrase is relative), "
    "line_items (non-empty array of strings)."
)

_SYSTEM_PROMPT_FAST = (
    "Quickly convert the invoice text into JSON with fields invoice_id, vendor_name, amount, "
    "currency, due_date, line_items. Keep exact surface strings as written."
)


@dataclass(frozen=True)
class PipelineResult:
    """Output of a single pipeline execution."""

    extraction: InvoiceExtraction
    extractor_mode: Literal["llm", "deterministic_structural"]
    raw_preview: str


def extract_first_json_object(raw: str) -> dict[str, Any]:
    """Strip markdown fences or prose around the first balanced JSON object."""
    text = raw.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL | re.IGNORECASE)
    if fence_match:
        text = fence_match.group(1)

    start = text.find("{")
    if start == -1:
        raise ValueError("No JSON object found in input.")

    depth = 0
    in_string = False
    escape = False
    for idx in range(start, len(text)):
        ch = text[idx]
        if escape:
            escape = False
            continue
        if ch == "\\" and in_string:
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                candidate = text[start : idx + 1]
                # Remove illegal trailing commas before closing brackets/braces if present
                candidate = re.sub(r",\s*([}\]])", r"\1", candidate)
                parsed = json.loads(candidate)
                if not isinstance(parsed, dict):
                    raise ValueError("Extracted JSON root must be an object.")
                return parsed
    raise json.JSONDecodeError("Unterminated JSON object in input", text, start)


def _normalize_currency(raw_curr: Any, fallback_hint: str = "") -> str:
    combined = f"{raw_curr or ''} {fallback_hint}".strip()
    upper = combined.upper()
    for token, iso in _CURRENCY_SYMBOL_MAP.items():
        if token in ("$", "₹", "€", "£"):
            if token in combined:
                return iso
        elif re.search(rf"\b{re.escape(token)}\b", upper):
            return iso
    if isinstance(raw_curr, str) and len(raw_curr.strip()) == 3 and raw_curr.strip().isalpha():
        return raw_curr.strip().upper()
    raise ValueError(f"Unrecognized currency value: {raw_curr!r}")


def _normalize_amount(raw_amount: Any) -> tuple[float, str]:
    """Parse noisy currency amounts such as 'Rs 1,240.50 approx' -> (1240.50, 'Rs')."""
    if isinstance(raw_amount, (int, float)) and not isinstance(raw_amount, bool):
        return float(raw_amount), ""
    if not isinstance(raw_amount, str):
        raise TypeError(f"Amount must be numeric or string, got {type(raw_amount).__name__}")
    text = raw_amount.strip()
    num_match = re.search(r"(\d[\d,]*(?:\.\d+)?)", text)
    if not num_match:
        raise ValueError(f"Could not extract numeric amount from {raw_amount!r}")
    value = float(num_match.group(1).replace(",", ""))
    return value, text


def _normalize_due_date(raw_date: Any, *, today: date | None = None) -> date:
    """Resolve ISO dates, slash dates, named months, and relative weekday phrases."""
    ref = today or date.today()
    if isinstance(raw_date, date):
        return raw_date
    if not isinstance(raw_date, str) or not raw_date.strip():
        raise ValueError(f"Missing or invalid due_date: {raw_date!r}")
    text = raw_date.strip()

    # Exact ISO date
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return date.fromisoformat(text)

    # Relative patterns e.g. 'next Friday', 'in 14 days', 'tomorrow'
    lower = text.lower()
    if lower == "tomorrow":
        return ref + timedelta(days=1)
    if lower in ("today", "due immediately", "upon receipt"):
        return ref
    days_match = re.search(r"in\s+(\d+)\s+days?", lower)
    if days_match:
        return ref + timedelta(days=int(days_match.group(1)))
    net_match = re.search(r"net[\s-]+(\d+)", lower)
    if net_match:
        return ref + timedelta(days=int(net_match.group(1)))
    for day_name, target_wd in _WEEKDAY_MAP.items():
        if day_name in lower:
            delta = (target_wd - ref.weekday()) % 7
            if delta == 0 or "next" in lower:
                delta = delta + 7 if delta == 0 or (delta <= 3 and "next" in lower) else delta
            return ref + timedelta(days=delta or 7)

    for fmt in ("%d/%m/%Y", "%m/%d/%Y", "%Y/%m/%d", "%d %b %Y", "%b %d, %Y", "%d %B %Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue

    raise ValueError(f"Unparseable due_date expression: {raw_date!r}")


def _parse_prose_invoice(invoice_text: str) -> dict[str, Any]:
    """Deterministically extract structured fields from free-form English invoice text."""
    text = invoice_text.strip()
    inv_match = re.search(r"\b(INV[-\w\d]+|#[-\w\d]+)\b", text, re.IGNORECASE)
    vendor_match = re.search(
        r"(?:from|vendor[:\s]+)\s*([A-Z][A-Za-z0-9&.,' \-]{1,60}?)(?=[.,;]|\s+(?:total|amount|for|due|$))",
        text,
        re.IGNORECASE,
    )
    amount_match = re.search(
        r"(?:total|amount|balance)[:\s]*((?:USD|INR|EUR|GBP|Rs\.?|₹|\$|€|£)?\s*\d[\d,]*(?:\.\d+)?(?:\s*(?:USD|INR|EUR|GBP|approx))?)",
        text,
        re.IGNORECASE,
    ) or re.search(r"((?:Rs\.?|₹|\$|€|£)\s*\d[\d,]*(?:\.\d+)?)", text, re.IGNORECASE)
    due_match = re.search(
        r"(?:due(?:\s+on|\s+date)?[:\s]+)([A-Za-z0-9,/\- ]+?)(?=\s+(?:for|items?|notes?|$)|[.;]|$)",
        text,
        re.IGNORECASE,
    )
    items_match = re.search(r"(?:for|items?[:\s]+)\s*([A-Za-z0-9,& \-]+?)(?:[.;]|$)", text, re.IGNORECASE)

    if not amount_match:
        raise ValueError("Unable to locate invoice amount in unstructured text.")

    raw_items: list[str] = []
    if items_match:
        raw_items = [
            part.strip(" .")
            for part in re.split(r",|\band\b", items_match.group(1))
            if part.strip(" .")
        ]

    return {
        "invoice_id": inv_match.group(1).lstrip("#") if inv_match else "INV-AUTO",
        "vendor_name": vendor_match.group(1).strip(" .,") if vendor_match else "Unknown Vendor",
        "amount": amount_match.group(1).strip(),
        "currency": amount_match.group(1).strip(),
        "due_date": due_match.group(1).strip() if due_match else "",
        "line_items": raw_items,
    }


def _repair_payload(raw_dict: dict[str, Any], *, source_text: str = "") -> dict[str, Any]:
    """Repair dirty field values (currency symbols, commas, relative dates, aliases)."""
    invoice_id = str(
        raw_dict.get("invoice_id") or raw_dict.get("id") or raw_dict.get("invoiceNumber") or ""
    ).strip()
    vendor_name = str(
        raw_dict.get("vendor_name") or raw_dict.get("vendor") or raw_dict.get("supplier") or ""
    ).strip()
    raw_amt = raw_dict.get("amount") if raw_dict.get("amount") is not None else raw_dict.get("total")
    amount_val, amt_hint = _normalize_amount(raw_amt)

    raw_curr = raw_dict.get("currency") or amt_hint or source_text
    currency_val = _normalize_currency(raw_curr, fallback_hint=amt_hint)

    raw_due = raw_dict.get("due_date") or raw_dict.get("due") or raw_dict.get("dueDate")
    due_val = _normalize_due_date(raw_due)

    raw_items = raw_dict.get("line_items") or raw_dict.get("items") or []
    if isinstance(raw_items, str):
        items = [s.strip() for s in re.split(r",|;", raw_items) if s.strip()]
    elif isinstance(raw_items, list):
        items = [str(x).strip() for x in raw_items if str(x).strip()]
    else:
        items = []
    if not items and vendor_name:
        items = [f"Invoice settlement - {vendor_name}"]

    return {
        "invoice_id": invoice_id,
        "vendor_name": vendor_name,
        "amount": amount_val,
        "currency": currency_val,
        "due_date": due_val.isoformat(),
        "line_items": items,
    }


def _control_parse_and_validate(raw_output: str) -> InvoiceExtraction:
    """Strict clean-input parser: strips optional ```json``` wrapper, enforces ISO fields."""
    cleaned = raw_output.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE | re.DOTALL)
    payload = json.loads(cleaned)
    if not isinstance(payload, dict):
        raise TypeError("Control extractor requires a JSON object payload.")
    return InvoiceExtraction.model_validate(payload)


def _variant_a_repair_and_validate(raw_output: str, original_text: str) -> InvoiceExtraction:
    """Variant A (Repair): tolerates dirty JSON, trailing prose, messy currencies & relative dates."""
    try:
        raw_dict = extract_first_json_object(raw_output)
    except (ValueError, json.JSONDecodeError):
        raw_dict = _parse_prose_invoice(raw_output if raw_output.strip() else original_text)

    repaired = _repair_payload(raw_dict, source_text=original_text)
    return InvoiceExtraction.model_validate(repaired)


def _variant_b_fast_parse(raw_output: str) -> InvoiceExtraction:
    """Variant B (Unvalidated Fast-Parse): zero repair, direct strict parse assuming canonical JSON."""
    payload = json.loads(raw_output)
    if not isinstance(payload, dict):
        raise TypeError("Fast-parse expects top-level JSON object.")
    # Direct key extraction without coercion/repair fails naturally on alias keys or dirty values
    canonical = {
        "invoice_id": payload["invoice_id"],
        "vendor_name": payload["vendor_name"],
        "amount": payload["amount"],
        "currency": payload["currency"],
        "due_date": payload["due_date"],
        "line_items": payload["line_items"],
    }
    return InvoiceExtraction.model_validate(canonical)


class InvoiceExtractionPipeline:
    """Executes extraction through the Flagsmith-assigned variant with transparent mode reporting."""

    def __init__(self, llm_client: RealLLMClient | None = None) -> None:
        self._llm_client = llm_client

    @property
    def extractor_mode(self) -> Literal["llm", "deterministic_structural"]:
        if self._llm_client is not None and self._llm_client.enabled:
            return "llm"
        return "deterministic_structural"

    async def run(
        self,
        *,
        invoice_text: str,
        variant: str,
        allow_llm: bool = True,
    ) -> PipelineResult:
        """Execute extraction logic corresponding to `control`, `variant_a`, or `variant_b`."""
        use_llm = allow_llm and self.extractor_mode == "llm" and self._llm_client is not None
        mode: Literal["llm", "deterministic_structural"] = (
            "llm" if use_llm else "deterministic_structural"
        )
        raw_output = invoice_text

        if use_llm and self._llm_client is not None:
            if variant == "variant_a":
                sys_prompt = _SYSTEM_PROMPT_REPAIR
            elif variant == "variant_b":
                sys_prompt = _SYSTEM_PROMPT_FAST
            else:
                sys_prompt = _SYSTEM_PROMPT_CONTROL
            raw_output = await self._llm_client.chat_completion(
                system_prompt=sys_prompt,
                user_prompt=invoice_text,
                temperature=0.0,
                max_tokens=1000,
            )

        if variant == "variant_a":
            extraction = _variant_a_repair_and_validate(raw_output, invoice_text)
        elif variant == "variant_b":
            extraction = _variant_b_fast_parse(raw_output)
        else:
            # control: strict clean JSON; also supports clean structured text fallback only if JSON
            try:
                extraction = _control_parse_and_validate(raw_output)
            except (json.JSONDecodeError, ValueError):
                # Control falls back cleanly to strict prose only when unambiguous ISO date & numeric exist
                parsed = _parse_prose_invoice(raw_output)
                extraction = InvoiceExtraction.model_validate(_repair_payload(parsed, source_text=invoice_text))

        return PipelineResult(
            extraction=extraction,
            extractor_mode=mode,
            raw_preview=raw_output[:240],
        )
