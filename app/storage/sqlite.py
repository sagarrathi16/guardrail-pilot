"""Embedded SQLite WAL store for telemetry, Bayesian snapshots, decisions, and audit logs."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS telemetry_events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp       TEXT NOT NULL,
    request_id      TEXT NOT NULL UNIQUE,
    user_id         TEXT NOT NULL,
    variant         TEXT NOT NULL,
    http_status     INTEGER NOT NULL,
    latency_ms      REAL NOT NULL,
    error_type      TEXT,
    error_detail    TEXT,
    flag_source     TEXT NOT NULL,
    source_tag      TEXT NOT NULL DEFAULT 'live_api'
);
CREATE INDEX IF NOT EXISTS idx_telemetry_variant_ts ON telemetry_events(variant, timestamp);

CREATE TABLE IF NOT EXISTS bayesian_snapshots (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    experiment_id           INTEGER NOT NULL,
    fetched_at              TEXT NOT NULL,
    win_probability         REAL,
    ci_low                  REAL,
    ci_high                 REAL,
    srm_detected            INTEGER NOT NULL DEFAULT 0,
    min_identities_per_arm  INTEGER NOT NULL DEFAULT 0,
    min_conversions_per_arm INTEGER NOT NULL DEFAULT 0,
    variant_stats_json      TEXT NOT NULL,
    raw_payload_json        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS decisions (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    experiment_id       INTEGER NOT NULL,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    state               TEXT NOT NULL,
    policy_verdict      TEXT NOT NULL,
    recommended_action  TEXT NOT NULL,
    brief_json          TEXT NOT NULL,
    api_diff_json       TEXT NOT NULL,
    approved_by         TEXT,
    resolved_at         TEXT,
    execution_error     TEXT
);

CREATE TABLE IF NOT EXISTS flagsmith_audit_log (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp            TEXT NOT NULL,
    actor                TEXT NOT NULL,
    method               TEXT NOT NULL,
    endpoint             TEXT NOT NULL,
    request_payload_json TEXT,
    http_status          INTEGER NOT NULL,
    response_summary     TEXT NOT NULL,
    duration_ms          REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS runtime_state (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
"""


def utc_now_iso() -> str:
    """Return UTC ISO-8601 timestamp string."""
    return datetime.now(UTC).isoformat()


class SQLiteStore:
    """Thread-safe SQLite WAL repository preventing 'database is locked' under concurrency."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            timeout=10.0,
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA busy_timeout=5000;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.executescript(SCHEMA_SQL)
            self._conn.commit()

    def close(self) -> None:
        """Cleanly close the underlying SQLite connection."""
        with self._lock:
            self._conn.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    # ------------------------------------------------------------------
    # Telemetry Events
    # ------------------------------------------------------------------
    def insert_telemetry(
        self,
        *,
        request_id: str,
        user_id: str,
        variant: str,
        http_status: int,
        latency_ms: float,
        error_type: str | None,
        error_detail: str | None,
        flag_source: str,
        source_tag: str = "live_api",
        timestamp: str | None = None,
    ) -> None:
        """Persist a single non-PII target request telemetry row."""
        truncated_detail = error_detail[:300] if error_detail else None
        ts = timestamp or utc_now_iso()
        with self._tx() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO telemetry_events (
                    timestamp, request_id, user_id, variant, http_status,
                    latency_ms, error_type, error_detail, flag_source, source_tag
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts,
                    request_id,
                    user_id,
                    variant,
                    http_status,
                    round(latency_ms, 3),
                    error_type,
                    truncated_detail,
                    flag_source,
                    source_tag,
                ),
            )

    def fetch_recent_telemetry(self, limit: int = 50, window_seconds: int | None = None) -> list[dict[str, Any]]:
        """Fetch recent telemetry events ordered newest first."""
        with self._lock:
            if window_seconds is not None:
                cutoff = datetime.fromtimestamp(time.time() - window_seconds, tz=UTC).isoformat()
                rows = self._conn.execute(
                    """
                    SELECT * FROM telemetry_events
                    WHERE timestamp >= ?
                    ORDER BY id DESC LIMIT ?
                    """,
                    (cutoff, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM telemetry_events ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [dict(r) for r in rows]

    def fetch_all_telemetry(self, since_epoch: float | None = None) -> list[dict[str, Any]]:
        """Fetch telemetry rows cleanly for rolling per-variant aggregation."""
        with self._lock:
            if since_epoch is not None:
                cutoff = datetime.fromtimestamp(since_epoch, tz=UTC).isoformat()
                rows = self._conn.execute(
                    "SELECT * FROM telemetry_events WHERE timestamp >= ? ORDER BY id ASC",
                    (cutoff,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM telemetry_events ORDER BY id ASC"
                ).fetchall()
        return [dict(r) for r in rows]

    def reset_telemetry_and_decisions(self) -> None:
        """Clean helper for stage resets between demo takes."""
        with self._tx() as conn:
            conn.execute("DELETE FROM telemetry_events;")
            conn.execute("DELETE FROM bayesian_snapshots;")
            conn.execute("DELETE FROM decisions;")
            conn.execute("DELETE FROM flagsmith_audit_log;")

    # ------------------------------------------------------------------
    # Bayesian Snapshots
    # ------------------------------------------------------------------
    def insert_bayesian_snapshot(
        self,
        *,
        experiment_id: int,
        win_probability: float | None,
        ci_low: float | None,
        ci_high: float | None,
        srm_detected: bool,
        min_identities_per_arm: int,
        min_conversions_per_arm: int,
        variant_stats: dict[str, Any],
        raw_payload: dict[str, Any],
    ) -> int:
        """Insert a normalized Flagsmith Bayesian snapshot row."""
        with self._tx() as conn:
            cur = conn.execute(
                """
                INSERT INTO bayesian_snapshots (
                    experiment_id, fetched_at, win_probability, ci_low, ci_high,
                    srm_detected, min_identities_per_arm, min_conversions_per_arm,
                    variant_stats_json, raw_payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    experiment_id,
                    utc_now_iso(),
                    win_probability,
                    ci_low,
                    ci_high,
                    1 if srm_detected else 0,
                    min_identities_per_arm,
                    min_conversions_per_arm,
                    json.dumps(variant_stats),
                    json.dumps(raw_payload),
                ),
            )
            return int(cur.lastrowid)

    def get_latest_bayesian_snapshot(self, experiment_id: int) -> dict[str, Any] | None:
        """Return most recent parsed Bayesian snapshot for experiment."""
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM bayesian_snapshots
                WHERE experiment_id = ?
                ORDER BY id DESC LIMIT 1
                """,
                (experiment_id,),
            ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["srm_detected"] = bool(d["srm_detected"])
        d["variant_stats"] = json.loads(d.pop("variant_stats_json"))
        d["raw_payload"] = json.loads(d.pop("raw_payload_json"))
        return d

    # ------------------------------------------------------------------
    # Decisions & HITL Workflow
    # ------------------------------------------------------------------
    def get_pending_decision(self, experiment_id: int) -> dict[str, Any] | None:
        """Return currently active PENDING_APPROVAL or EXECUTION_FAILED decision if present."""
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM decisions
                WHERE experiment_id = ? AND state IN ('PENDING_APPROVAL', 'EXECUTION_FAILED')
                ORDER BY id DESC LIMIT 1
                """,
                (experiment_id,),
            ).fetchone()
        return self._decode_decision(row) if row else None

    def get_latest_decision(self, experiment_id: int) -> dict[str, Any] | None:
        """Return latest decision in any state."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM decisions WHERE experiment_id = ? ORDER BY id DESC LIMIT 1",
                (experiment_id,),
            ).fetchone()
        return self._decode_decision(row) if row else None

    def get_decision(self, decision_id: int) -> dict[str, Any] | None:
        """Fetch decision by primary ID."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM decisions WHERE id = ?",
                (decision_id,),
            ).fetchone()
        return self._decode_decision(row) if row else None

    def list_decisions(self, limit: int = 30) -> list[dict[str, Any]]:
        """List recent decisions newest first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM decisions ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._decode_decision(r) for r in rows]

    def upsert_pending_decision(
        self,
        *,
        experiment_id: int,
        policy_verdict: str,
        recommended_action: str,
        brief: dict[str, Any],
        api_diff: dict[str, Any],
    ) -> dict[str, Any]:
        """Update existing PENDING_APPROVAL if same verdict, else insert new pending decision."""
        now = utc_now_iso()
        existing = self.get_pending_decision(experiment_id)
        if existing and existing["state"] == "PENDING_APPROVAL" and existing["policy_verdict"] == policy_verdict:
            with self._tx() as conn:
                conn.execute(
                    """
                    UPDATE decisions
                    SET updated_at = ?, recommended_action = ?, brief_json = ?, api_diff_json = ?
                    WHERE id = ?
                    """,
                    (now, recommended_action, json.dumps(brief), json.dumps(api_diff), existing["id"]),
                )
            return self.get_decision(existing["id"])  # type: ignore[return-value]

        with self._tx() as conn:
            # Close out any stale prior pending row if verdict escalated cleanly
            if existing and existing["state"] == "PENDING_APPROVAL":
                conn.execute(
                    "UPDATE decisions SET state = 'SUPERSEDED', updated_at = ? WHERE id = ?",
                    (now, existing["id"]),
                )
            cur = conn.execute(
                """
                INSERT INTO decisions (
                    experiment_id, created_at, updated_at, state, policy_verdict,
                    recommended_action, brief_json, api_diff_json
                ) VALUES (?, ?, ?, 'PENDING_APPROVAL', ?, ?, ?, ?)
                """,
                (
                    experiment_id,
                    now,
                    now,
                    policy_verdict,
                    recommended_action,
                    json.dumps(brief),
                    json.dumps(api_diff),
                ),
            )
            dec_id = int(cur.lastrowid)
        return self.get_decision(dec_id)  # type: ignore[return-value]

    def resolve_decision(
        self,
        decision_id: int,
        *,
        new_state: str,
        approved_by: str | None = None,
        execution_error: str | None = None,
    ) -> dict[str, Any]:
        """Transition decision record after human Approve, Reject, or fail-closed error."""
        now = utc_now_iso()
        with self._tx() as conn:
            conn.execute(
                """
                UPDATE decisions
                SET state = ?, updated_at = ?, approved_by = COALESCE(?, approved_by),
                    resolved_at = ?, execution_error = ?
                WHERE id = ?
                """,
                (new_state, now, approved_by, now, execution_error, decision_id),
            )
        dec = self.get_decision(decision_id)
        assert dec is not None
        return dec

    @staticmethod
    def _decode_decision(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["brief"] = json.loads(d.pop("brief_json"))
        d["api_diff"] = json.loads(d.pop("api_diff_json"))
        return d

    # ------------------------------------------------------------------
    # Audit Log (Strict Zero-Secret Rule)
    # ------------------------------------------------------------------
    def append_audit_log(
        self,
        *,
        actor: str,
        method: str,
        endpoint: str,
        request_payload: dict[str, Any] | None,
        http_status: int,
        response_summary: str,
        duration_ms: float,
    ) -> None:
        """Append immutable audit log row (never stores headers/secrets)."""
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO flagsmith_audit_log (
                    timestamp, actor, method, endpoint, request_payload_json,
                    http_status, response_summary, duration_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    utc_now_iso(),
                    actor,
                    method,
                    endpoint,
                    json.dumps(request_payload) if request_payload is not None else None,
                    http_status,
                    response_summary[:500],
                    round(duration_ms, 2),
                ),
            )

    def fetch_audit_logs(self, limit: int = 50) -> list[dict[str, Any]]:
        """Fetch recent Flagsmith audit entries newest first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM flagsmith_audit_log ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            raw_req = d.pop("request_payload_json")
            d["request_payload"] = json.loads(raw_req) if raw_req else None
            out.append(d)
        return out

    # ------------------------------------------------------------------
    # Runtime Key/Value State (Cooldown Lock & Metadata)
    # ------------------------------------------------------------------
    def get_state(self, key: str, default: str | None = None) -> str | None:
        """Read persistent runtime key."""
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM runtime_state WHERE key = ?",
                (key,),
            ).fetchone()
        return str(row["value"]) if row else default

    def set_state(self, key: str, value: str) -> None:
        """Persist runtime key atomically across restarts."""
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO runtime_state (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, value, utc_now_iso()),
            )
