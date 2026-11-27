"""Centralized runtime settings loaded strictly from environment variables / .env."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings enforcing secret isolation and Flagsmith URL hygiene."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Flagsmith SDK + Management REST Control Plane
    flagsmith_api_url: str = Field(default="http://localhost:8000/api/v1/")
    flagsmith_events_url: str = Field(default="http://localhost:8000/api/")
    flagsmith_mgmt_api_url: str = Field(default="http://localhost:8000/api/v1/")
    flagsmith_server_key: str = Field(default="")
    flagsmith_env_key: str = Field(default="")
    flagsmith_api_key: str = Field(default="")
    flagsmith_project_id: int = Field(default=1, ge=1)
    flagsmith_experiment_id: int = Field(default=1, ge=1)
    flagsmith_feature_name: str = Field(default="extraction_pipeline_mode", min_length=1)

    # SDK resilience + RT-01 recovery cadence
    flagsmith_sdk_refresh_seconds: int = Field(default=2, ge=1, le=60)
    flagsmith_event_buffer_items: int = Field(default=500, ge=1)

    # External LLM API (Defaults to Google AI Studio Free Tier Gemini 3.5 Flash-Lite OpenAI-compat)
    llm_base_url: str = Field(default="https://generativelanguage.googleapis.com/v1beta/openai")
    llm_model: str = Field(default="gemini-3.5-flash-lite")
    llm_api_key: str = Field(default="")
    llm_timeout_seconds: float = Field(default=20.0, ge=1.0, le=120.0)
    llm_use_for_corpus: bool = Field(default=False)

    # Storage & Policy Thresholds
    pilot_db_path: str = Field(default="./data/guardrail_pilot.db")
    guardrail_error_rate_max: float = Field(default=0.05, gt=0.0, le=1.0)
    guardrail_min_requests: int = Field(default=20, ge=1)
    guardrail_latency_p95_max_ms: float = Field(default=2500.0, gt=0.0)
    flagsmith_refresh_cooldown_seconds: int = Field(default=305, ge=60)
    sentinel_tick_seconds: float = Field(default=1.0, ge=0.2)
    bayesian_poll_seconds: float = Field(default=10.0, ge=2.0)

    # Strictly isolated offline test/fallback toggle
    pilot_offline_fallback: bool = Field(default=False)
    flagsmith_offline_env_path: str = Field(default="./fixtures/offline_environment.json")

    # Crowd Showcase Rate Limiting & Input Bounds
    crowd_max_text_chars: int = Field(default=8000, ge=100, le=32000)
    crowd_rate_limit_rpm: int = Field(default=180, ge=10)

    @field_validator("flagsmith_api_url", "flagsmith_mgmt_api_url")
    @classmethod
    def ensure_v1_trailing_slash(cls, v: str) -> str:
        """Ensure Flagsmith API URLs carry a trailing slash."""
        cleaned = v.strip()
        if cleaned and not cleaned.endswith("/"):
            cleaned += "/"
        return cleaned

    @field_validator("flagsmith_events_url")
    @classmethod
    def ensure_valid_events_base_url(cls, v: str) -> str:
        """
        Enforce Flagsmith SDK Trap #2:
        SDK appends 'v1/events', so local URL MUST end with '/api/' (never '/api/v1/')
        and Cloud URL MUST end with '/'.
        """
        cleaned = v.strip()
        if not cleaned:
            return "http://localhost:8000/api/"
        if "/api/v1" in cleaned:
            cleaned = cleaned.replace("/api/v1/", "/api/").replace("/api/v1", "/api/")
        if not cleaned.endswith("/"):
            cleaned += "/"
        return cleaned

    @property
    def has_real_llm_key(self) -> bool:
        """True only when a non-placeholder external LLM API key is configured."""
        k = self.llm_api_key.strip()
        return bool(k) and "replace_with" not in k.lower() and len(k) >= 8

    @property
    def has_real_flagsmith_keys(self) -> bool:
        """True only when non-placeholder Flagsmith SDK + Management keys exist."""
        sk = self.flagsmith_server_key.strip()
        ak = self.flagsmith_api_key.strip()
        return (
            sk.startswith("ser.")
            and "replace_with" not in sk.lower()
            and bool(ak)
            and "replace_with" not in ak.lower()
        )

    @property
    def extractor_mode(self) -> Literal["llm", "deterministic_structural"]:
        """Explicitly disclose whether live LLM calls or structural fallback extractors are active."""
        return "llm" if self.has_real_llm_key else "deterministic_structural"

    def resolve_db_path(self) -> Path:
        """Ensure parent directory exists for SQLite file."""
        p = Path(self.pilot_db_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached Settings loader for FastAPI dependency injection."""
    return Settings()
