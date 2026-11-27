"""Real Flagsmith Python SDK adapter for experiment evaluation and conversion events."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

import requests
from flagsmith import Flagsmith
from flagsmith.analytics import EventProcessorConfig
from flagsmith.models import DefaultFlag, Flag
from flagsmith.offline_handlers import LocalFileHandler

from app.adapters.ports import FlagDecision

logger = logging.getLogger(__name__)


def _default_flag_handler(feature_name: str) -> DefaultFlag:
    """Fail-closed default handler always routing to validated control when Flagsmith is unreachable."""
    return DefaultFlag(enabled=True, value="control")


class RealFlagsmithSDKAdapter:
    """Wraps flagsmith.Flagsmith with local evaluation + fast exposure/event flushing."""

    def __init__(
        self,
        *,
        server_key: str,
        api_url: str,
        events_url: str,
        refresh_interval_seconds: int = 2,
        event_buffer_items: int = 500,
        offline_doc_path: str | None = None,
    ) -> None:
        self._server_key = server_key.strip()
        self._api_url = api_url
        self._events_url = events_url
        self._refresh_interval_seconds = refresh_interval_seconds
        self._lock = threading.Lock()
        self._exposure_count = 0
        self._event_count = 0
        self._last_error: str | None = None
        self._last_source = "unconfigured"
        self._offline_mode_active = False

        offline_handler = None
        if offline_doc_path and Path(offline_doc_path).exists():
            offline_handler = LocalFileHandler(offline_doc_path)

        if not self._server_key:
            raise ValueError("FLAGSMITH_SERVER_KEY is required for live Flagsmith SDK evaluation.")

        enable_local = self._server_key.startswith("ser.")
        try:
            self._client: Flagsmith | None = Flagsmith(
                environment_key=self._server_key,
                api_url=api_url,
                enable_local_evaluation=enable_local,
                environment_refresh_interval_seconds=refresh_interval_seconds,
                enable_events=True,
                event_processor_config=EventProcessorConfig(
                    events_api_url=events_url,
                    max_buffer_items=event_buffer_items,
                    flush_interval_seconds=0.5,
                ),
                offline_handler=offline_handler,
                default_flag_handler=None if offline_handler else _default_flag_handler,
                request_timeout_seconds=10,
            )
            self._last_source = "flagsmith_live"
        except (requests.RequestException, ValueError, RuntimeError, OSError) as exc:
            self._last_error = str(exc)
            logger.exception("Failed initializing live Flagsmith SDK")
            if offline_handler is not None:
                self._client = Flagsmith(
                    offline_mode=True,
                    offline_handler=offline_handler,
                )
                self._offline_mode_active = True
                self._last_source = "flagsmith_offline_doc"
            else:
                self._client = None
                self._last_source = "default_fallback"

    def get_experiment_flag(self, feature_name: str, user_id: str) -> FlagDecision:
        """Evaluate experiment variant cleanly; only emits $flag_exposure in live event mode."""
        if self._client is None:
            with self._lock:
                self._last_source = "default_fallback"
            return FlagDecision(
                enabled=True,
                variant="control",
                value="control",
                in_experiment=False,
                source="default_fallback",
            )

        try:
            if self._offline_mode_active:
                flags = self._client.get_identity_flags(identifier=user_id)
                flag = flags.get_flag(feature_name)
                src = "flagsmith_offline_doc"
            else:
                flag = self._client.get_experiment_flag(
                    feature_name=feature_name,
                    identifier=user_id,
                )
                has_live_doc = (
                    not getattr(self._client, "enable_local_evaluation", False)
                    or getattr(self._client, "_environment_updated_at", None) is not None
                )
                src = "flagsmith_live" if has_live_doc else "flagsmith_offline_doc"

            if isinstance(flag, Flag):
                in_exp = bool(flag.experiment and flag.experiment.in_experiment)
                raw_val = flag.value
                variant = flag.variant or (
                    str(raw_val)
                    if isinstance(raw_val, str) and raw_val.strip()
                    else ("control" if flag.enabled else "off")
                )
                with self._lock:
                    self._last_error = None
                    self._last_source = src
                    if in_exp and src == "flagsmith_live":
                        self._exposure_count += 1
                return FlagDecision(
                    enabled=bool(flag.enabled),
                    variant=variant,
                    value=raw_val,
                    in_experiment=in_exp,
                    source=src,
                )

            # DefaultFlag returned when feature missing or remote offline handler fallback
            with self._lock:
                self._last_source = "default_fallback"
            return FlagDecision(
                enabled=bool(flag.enabled),
                variant="control",
                value=flag.value,
                in_experiment=False,
                source="default_fallback",
            )
        except (requests.RequestException, ValueError, RuntimeError, OSError, KeyError, TypeError) as exc:
            logger.warning("Flagsmith flag evaluation failed cleanly to control: %s", exc)
            with self._lock:
                self._last_error = str(exc)
                self._last_source = "default_fallback"
            return FlagDecision(
                enabled=True,
                variant="control",
                value="control",
                in_experiment=False,
                source="default_fallback",
            )

    def track_event(self, event_name: str, user_id: str, value: float | None = None) -> None:
        """Emit conversion event to Flagsmith Events API when live event processor is active."""
        if self._client is None or self._offline_mode_active:
            return
        try:
            self._client.track_event(
                event=event_name,
                identifier=user_id,
                value=value,
            )
            with self._lock:
                self._event_count += 1
        except (requests.RequestException, ValueError, RuntimeError, OSError) as exc:
            logger.warning("Flagsmith track_event failed (%s): %s", event_name, exc)
            with self._lock:
                self._last_error = str(exc)

    def health_status(self) -> dict[str, Any]:
        """Return live Flagsmith connection diagnostics and Delete-Test status."""
        env_updated = None
        if self._client is not None:
            raw_dt = getattr(self._client, "_environment_updated_at", None)
            if raw_dt is not None:
                env_updated = raw_dt.isoformat()
        local_eval = bool(
            self._client and getattr(self._client, "enable_local_evaluation", False)
        )
        connected = bool(
            self._client is not None
            and not self._offline_mode_active
            and (not local_eval or env_updated is not None)
        )
        effective_mode = (
            "flagsmith_offline_doc"
            if (not connected and self._client is not None and not self._offline_mode_active)
            else self._last_source
        )
        with self._lock:
            return {
                "connected": connected,
                "mode": effective_mode,
                "api_url": self._api_url,
                "events_url": self._events_url,
                "refresh_interval_seconds": self._refresh_interval_seconds,
                "local_evaluation": bool(
                    self._client and getattr(self._client, "enable_local_evaluation", False)
                ),
                "environment_updated_at": env_updated,
                "exposure_events_sent": self._exposure_count,
                "conversion_events_sent": self._event_count,
                "last_error": self._last_error,
            }

    def flush_events(self) -> None:
        """Flush currently buffered Flagsmith events cleanly without closing SDK."""
        if self._client is not None and not self._offline_mode_active:
            try:
                self._client.flush_events()
            except (requests.RequestException, ValueError, RuntimeError, OSError) as exc:
                logger.warning("Flagsmith flush_events warning: %s", exc)

    def flush_and_close(self) -> None:
        """Flush buffered Flagsmith events cleanly on application shutdown."""
        if self._client is not None:
            try:
                self._client.close(timeout_seconds=3.0)
            except (requests.RequestException, ValueError, RuntimeError, OSError) as exc:
                logger.warning("Error closing Flagsmith SDK cleanly: %s", exc)
