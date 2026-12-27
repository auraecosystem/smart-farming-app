# sync_validator.py
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from typing import Iterable

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "pending": {"inflight", "rejected"},
    "inflight": {"acked", "pending", "rejected", "conflict"},
    "acked": set(),
    "rejected": set(),
    "conflict": {"pending", "rejected"},
}

TERMINAL_STATES = {"acked", "rejected"}


class SyncInvariantError(RuntimeError):
    """Raised when a telemetry state transition or integrity check fails."""


@dataclass(frozen=True)
class BatchReceipt:
    event_id: str
    status: str  # "acked" | "duplicate" | "rejected" | "conflict"
    error_code: str | None = None


def canonical_payload_sha256(record: dict) -> str:
    canonical = {
        "event_id": record["event_id"],
        "schema_version": record["schema_version"],
        "farm_id": record["farm_id"],
        "node_id": record["node_id"],
        "sensor_id": record["sensor_id"],
        "seq_no": record["seq_no"],
        "recorded_at_ms": record["recorded_at_ms"],
        "metric": record["metric"],
        "value": record["value"],
        "unit": record["unit"],
        "quality_flags": record["quality_flags"],
    }
    raw = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def init_db(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=FULL;")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS telemetry_outbox (
            event_id TEXT PRIMARY KEY,
            schema_version INTEGER NOT NULL,
            farm_id TEXT NOT NULL,
            node_id TEXT NOT NULL,
            sensor_id TEXT NOT NULL,
            seq_no INTEGER NOT NULL,
            recorded_at_ms INTEGER NOT NULL,
            ingested_at_ms INTEGER NOT NULL,
            metric TEXT NOT NULL,
            value REAL NOT NULL,
            unit TEXT NOT NULL,
            quality_flags INTEGER NOT NULL DEFAULT 0,
            payload_sha256 TEXT NOT NULL,
            sync_state TEXT NOT NULL,
            attempt_count INTEGER NOT NULL DEFAULT 0,
            lease_expires_ms INTEGER,
            last_error_code TEXT,
            UNIQUE (node_id, seq_no)
        );
        CREATE TABLE IF NOT EXISTS telemetry_quarantine (
            quarantine_id TEXT PRIMARY KEY,
            raw_frame_b64 TEXT NOT NULL,
            source_transport TEXT NOT NULL,
            ingested_at_ms INTEGER NOT NULL,
            error_code TEXT NOT NULL,
            error_detail TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sync_cursors (
            channel_id TEXT PRIMARY KEY,
            last_acked_seq INTEGER NOT NULL DEFAULT 0,
            server_watermark TEXT NOT NULL DEFAULT '',
            updated_at_ms INTEGER NOT NULL
        );
        """
    )


def ingest_record(conn: sqlite3.Connection, record: dict, bounds: tuple[float, float] = (-50.0, 120.0)) -> str:
    required = {
        "event_id", "schema_version", "farm_id", "node_id", "sensor_id",
        "seq_no", "recorded_at_ms", "ingested_at_ms", "metric", "value", "unit", "payload_sha256"
    }
    if record.get("schema_version") != 1 or not required.issubset(record.keys()):
        quarantine_frame(conn, json.dumps(record), "edge_ipc", record.get("ingested_at_ms", 0), "ERR_SCHEMA_MISMATCH", "missing or unsupported schema")
        return "quarantined"

    expected_sha = canonical_payload_sha256({**record, "quality_flags": record.get("quality_flags", 0)})
    if record["payload_sha256"] != expected_sha:
        quarantine_frame(conn, json.dumps(record), "edge_ipc", record["ingested_at_ms"], "ERR_DIGEST_MISMATCH", "sha256 mismatch")
        return "quarantined"

    flags = int(record.get("quality_flags", 0))
    lo, hi = bounds
    if not (lo <= float(record["value"]) <= hi):
        flags |= 2  # out_of_range preserved, not silently dropped
    if record["ingested_at_ms"] - record["recorded_at_ms"] > 86_400_000:
        flags |= 1  # stale_clock

    with conn:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO telemetry_outbox (
                event_id, schema_version, farm_id, node_id, sensor_id, seq_no,
                recorded_at_ms, ingested_at_ms, metric, value, unit, quality_flags,
                payload_sha256, sync_state, attempt_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0)
            """,
            (
                record["event_id"], record["schema_version"], record["farm_id"],
                record["node_id"], record["sensor_id"], record["seq_no"],
                record["recorded_at_ms"], record["ingested_at_ms"], record["metric"],
                record["value"], record["unit"], flags, record["payload_sha256"],
            ),
        )
    return "inserted" if cur.rowcount == 1 else "duplicate"


def quarantine_frame(conn: sqlite3.Connection, raw: str, transport: str, ts_ms: int, code: str, detail: str) -> None:
    qid = hashlib.sha256(f"{transport}:{ts_ms}:{code}:{raw}".encode("utf-8")).hexdigest()[:32]
    with conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO telemetry_quarantine
                (quarantine_id, raw_frame_b64, source_transport, ingested_at_ms, error_code, error_detail)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (qid, raw, transport, ts_ms, code, detail),
        )


def reap_expired_leases(conn: sqlite3.Connection, now_ms: int) -> int:
    with conn:
        cur = conn.execute(
            """
            UPDATE telemetry_outbox
            SET sync_state = 'pending', lease_expires_ms = NULL, last_error_code = 'ERR_LEASE_EXPIRED'
            WHERE sync_state = 'inflight' AND lease_expires_ms IS NOT NULL AND lease_expires_ms <= ?
            """,
            (now_ms,),
        )
        return cur.rowcount


def checkout_batch(conn: sqlite3.Connection, limit: int, now_ms: int, lease_ms: int = 30_000) -> list[dict]:
    conn.isolation_level = None
    conn.execute("BEGIN IMMEDIATE")
    try:
        rows = conn.execute(
            """
            SELECT event_id, node_id, seq_no, attempt_count
            FROM telemetry_outbox
            WHERE sync_state = 'pending'
            ORDER BY recorded_at_ms ASC, event_id ASC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        expiry = now_ms + lease_ms
        out = []
        for event_id, node_id, seq_no, attempts in rows:
            transition_state(conn, event_id, "inflight", attempt_delta=1, lease_expires_ms=expiry, error_code=None)
            out.append({"event_id": event_id, "node_id": node_id, "seq_no": seq_no, "attempt": attempts + 1})
        conn.execute("COMMIT")
        return out
    except Exception:
        conn.execute("ROLLBACK")
        raise


def transition_state(
    conn: sqlite3.Connection,
    event_id: str,
    target_state: str,
    *,
    attempt_delta: int = 0,
    lease_expires_ms: int | None = None,
    error_code: str | None = None,
) -> None:
    row = conn.execute("SELECT sync_state FROM telemetry_outbox WHERE event_id = ?", (event_id,)).fetchone()
    if row is None:
        raise SyncInvariantError(f"unknown event_id: {event_id}")
    current = row[0]
    if target_state not in ALLOWED_TRANSITIONS[current]:
        raise SyncInvariantError(f"illegal transition {current} -> {target_state} for {event_id}")
    conn.execute(
        """
        UPDATE telemetry_outbox
        SET sync_state = ?,
            attempt_count = attempt_count + ?,
            lease_expires_ms = ?,
            last_error_code = ?
        WHERE event_id = ?
        """,
        (target_state, attempt_delta, lease_expires_ms, error_code, event_id),
    )


def apply_receipts(conn: sqlite3.Connection, receipts: Iterable[BatchReceipt], now_ms: int) -> None:
    status_map = {
        "acked": ("acked", None),
        "duplicate": ("acked", None),
        "rejected": ("rejected", None),
        "conflict": ("conflict", None),
    }
    conn.isolation_level = None
    conn.execute("BEGIN IMMEDIATE")
    try:
        for r in receipts:
            if r.status not in status_map:
                raise SyncInvariantError(f"unknown receipt status: {r.status}")
            target, _ = status_map[r.status]
            err = r.error_code or ("ERR_CONFLICT" if target == "conflict" else None)
            transition_state(conn, r.event_id, target, lease_expires_ms=None, error_code=err)
        conn.execute(
            """
            INSERT INTO sync_cursors (channel_id, last_acked_seq, server_watermark, updated_at_ms)
            VALUES (
                'default',
                COALESCE((SELECT MAX(seq_no) FROM telemetry_outbox WHERE sync_state = 'acked'), 0),
                ?,
                ?
            )
            ON CONFLICT(channel_id) DO UPDATE SET
                last_acked_seq = MAX(sync_cursors.last_acked_seq, excluded.last_acked_seq),
                server_watermark = excluded.server_watermark,
                updated_at_ms = excluded.updated_at_ms
            """,
            (str(now_ms), now_ms),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
