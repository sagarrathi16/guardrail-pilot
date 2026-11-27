"""Idempotent bootstrap & secret-preservation tests using mocked HTTP endpoints."""

from __future__ import annotations

import json
from pathlib import Path

from scripts.bootstrap import _write_env_preserving_llm


def test_write_env_preserves_existing_llm_api_key(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "LLM_BASE_URL=https://api.openai.com/v1\nLLM_MODEL=gpt-4o-mini\nLLM_API_KEY=sk-user-key-keep\n",
        encoding="utf-8",
    )
    _write_env_preserving_llm(
        env_file,
        {
            "FLAGSMITH_API_URL": "http://localhost:8000/api/v1/",
            "FLAGSMITH_EVENTS_URL": "http://localhost:8000/api/",
            "FLAGSMITH_SERVER_KEY": "ser.mocked_1234",
            "FLAGSMITH_ENV_KEY": "env_mocked_1234",
            "FLAGSMITH_API_KEY": "master.mocked_1234",
        },
    )
    content = env_file.read_text(encoding="utf-8")
    assert "LLM_API_KEY=sk-user-key-keep" in content
    assert "FLAGSMITH_EVENTS_URL=http://localhost:8000/api/" in content
    assert "FLAGSMITH_SERVER_KEY=ser.mocked_1234" in content


def test_offline_environment_fixture_contains_no_real_secrets() -> None:
    doc = json.loads(Path("fixtures/offline_environment.json").read_text(encoding="utf-8"))
    raw = json.dumps(doc)
    assert "ser." not in raw
    assert doc["api_key"] == "offline_demo_env_key"
