# test_sync_validator.py
import sqlite3
import pytest
from sync_validator import (
    BatchReceipt,
    SyncInvariantError,
    apply_receipts,
    canonical_payload_sha256,
    checkout_batch,
    init_db,
    ingest_record,
    reap_expired_leases,
)


def _mk_record(seq_no: int, value: float = 34.2, ts_offset: int = 0) -> dict:
    rec = {
        "event_id": f"evt-{seq_no:04d}",
        "schema_version": 1,
        "farm_id": "farm:ng-01",
        "node_id": "node-b4",
        "sensor_id": "s-moisture-02",
        "seq_no": seq_no,
        "recorded_at_ms": 1766808000000 + ts_offset,
        "ingested_at_ms": 1766808001000 + ts_offset,
        "metric": "soil_moisture_pct",
        "value": value,
        "unit": "pct",
        "quality_flags": 0,
    }
    rec["payload_sha256"] = canonical_payload_sha256(rec)
    return rec


def test_idempotency_and_quarantine():
    conn = sqlite3.connect(":memory:")
    init_db(conn)
    rec = _mk_record(1)
    assert ingest_record(conn, rec) == "inserted"
    assert ingest_record(conn, rec) == "duplicate"

    bad = {**rec, "event_id": "evt-bad", "seq_no": 2, "payload_sha256": "deadbeef"}
    assert ingest_record(conn, bad) == "quarantined"
    q_count = conn.execute("SELECT COUNT(*) FROM telemetry_quarantine").fetchone()[0]
    assert q_count == 1


def test_partial_batch_reject_and_lease_reap():
    conn = sqlite3.connect(":memory:")
    init_db(conn)
    ingest_record(conn, _mk_record(10, ts_offset=1000))
    ingest_record(conn, _mk_record(11, ts_offset=2000))

    batch = checkout_batch(conn, limit=2, now_ms=10_000, lease_ms=5_000)
    assert [b["event_id"] for b in batch] == ["evt-0010", "evt-0011"]

    apply_receipts(
        conn,
        [
            BatchReceipt("evt-0010", "acked"),
            BatchReceipt("evt-0011", "rejected", "ERR_OUT_OF_RANGE"),
        ],
        now_ms=12_000,
    )
    states = dict(conn.execute("SELECT event_id, sync_state FROM telemetry_outbox").fetchall())
    assert states == {"evt-0010": "acked", "evt-0011": "rejected"}

    with pytest.raises(SyncInvariantError):
        apply_receipts(conn, [BatchReceipt("evt-0010", "pending")], now_ms=13_000)

    ingest_record(conn, _mk_record(12, ts_offset=3000))
    checkout_batch(conn, limit=1, now_ms=20_000, lease_ms=1_000)
    reaped = reap_expired_leases(conn, now_ms=25_000)
    assert reaped == 1
    assert conn.execute("SELECT sync_state FROM telemetry_outbox WHERE event_id='evt-0012'").fetchone()[0] == "pending"
