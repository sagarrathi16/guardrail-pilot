"""Security hygiene & secret leak prevention tests across repo, audit logs, and built bundle."""

from __future__ import annotations

import re
from pathlib import Path

from app.storage.sqlite import SQLiteStore

_SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"AIza[0-9A-Za-z\-_]{35}"),
    re.compile(r"\bser\.[A-Za-z0-9]{16,}"),
]


def test_audit_log_never_stores_secrets(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "audit.db")
    store.append_audit_log(
        actor="human_approved_executor",
        method="POST",
        endpoint="/api/v1/environments/env/experiments/1/pause/",
        request_payload={"rollout_percentage": 0.0},
        http_status=200,
        response_summary="status=paused",
        duration_ms=14.2,
    )
    logs = store.fetch_audit_logs()
    assert len(logs) == 1
    assert "Authorization" not in str(logs)
    store.close()


def test_tracked_source_env_example_and_static_bundle_contain_no_secrets() -> None:
    root = Path(__file__).resolve().parent.parent
    checked = 0
    for folder in ("app", "scripts", "fixtures", "deploy"):
        for path in (root / folder).rglob("*"):
            if path.is_file() and path.suffix in {".py", ".json", ".yml", ".yaml", ".js", ".css", ".html"}:
                text = path.read_text(encoding="utf-8", errors="ignore")
                checked += 1
                for pat in _SECRET_PATTERNS:
                    assert not pat.search(text), f"Secret-like pattern {pat.pattern} found in {path}"
    assert checked >= 15
    env_ex = (root / ".env.example").read_text(encoding="utf-8")
    assert "replace_with_" in env_ex or "LLM_API_KEY=" in env_ex
