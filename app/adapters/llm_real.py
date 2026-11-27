"""Real LLM OpenAI-compatible adapter with bounded retry and explicit mode reporting."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)


class LLMClientError(RuntimeError):
    """Raised when live LLM transport or API invocation fails."""


class RealLLMClient:
    """Async HTTP client supporting OpenAI, Gemini OpenAI-compat, and OpenRouter endpoints."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str,
        timeout_seconds: float = 20.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key.strip()
        self.timeout_seconds = timeout_seconds
        self._external_client = client
        self._client = client or httpx.AsyncClient(timeout=timeout_seconds)

    @property
    def enabled(self) -> bool:
        """True only when a valid non-placeholder API key is configured."""
        return bool(self.api_key) and "replace_with" not in self.api_key.lower()

    async def aclose(self) -> None:
        """Close owned HTTP client."""
        if self._external_client is None:
            await self._client.aclose()

    async def chat_completion(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.0,
        max_tokens: int = 500,
    ) -> str:
        """Execute a live chat completion with 1 bounded backoff retry on transient 429/5xx."""
        if not self.enabled:
            raise LLMClientError("LLM_API_KEY is not configured.")

        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self.model,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }

        last_err: Exception | None = None
        for attempt in range(3):
            try:
                resp = await self._client.post(url, headers=headers, json=payload)
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                    retry_after = resp.headers.get("Retry-After", "")
                    try:
                        delay = min(4.0, max(0.25, float(retry_after)))
                    except ValueError:
                        delay = 0.5 * (attempt + 1)
                    await asyncio.sleep(delay)
                    continue
                resp.raise_for_status()
                body = resp.json()
                content = body["choices"][0]["message"]["content"]
                return str(content)
            except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
                last_err = exc
                logger.warning("LLM request attempt %s failed: %s", attempt + 1, exc)
                if attempt < 2:
                    await asyncio.sleep(0.25 * (attempt + 1))
        raise LLMClientError(f"Live LLM call failed: {last_err}")
