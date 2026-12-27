# Append / integrate into sync_validator.py
from lora_sms_codec import CodecSecurityError, KeyRecord, unpack_frame


def init_security_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS node_replay_state (
            node_id TEXT PRIMARY KEY,
            last_accepted_seq INTEGER NOT NULL DEFAULT -1,
            active_key_id INTEGER NOT NULL,
            grace_key_id INTEGER,
            grace_until_ms INTEGER,
            updated_at_ms INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS node_key_events (
            event_id TEXT PRIMARY KEY,
            node_id TEXT NOT NULL,
            old_key_id INTEGER NOT NULL,
            new_key_id INTEGER NOT NULL,
            effective_at_ms INTEGER NOT NULL,
            grace_until_ms INTEGER NOT NULL
        );
        """
    )


def rotate_node_key(
    conn: sqlite3.Connection,
    *,
    event_id: str,
    node_id: str,
    old_key_id: int,
    new_key_id: int,
    effective_at_ms: int,
    grace_ms: int = 300_000,
) -> None:
    grace_until_ms = effective_at_ms + grace_ms
    conn.isolation_level = None
    conn.execute("BEGIN IMMEDIATE")
    try:
        cur = conn.execute(
            "SELECT active_key_id FROM node_replay_state WHERE node_id = ?",
            (node_id,),
        ).fetchone()
        if cur is not None and cur[0] != old_key_id:
            raise SyncInvariantError(f"key rotation mismatch for {node_id}: expected {old_key_id}, got {cur[0]}")

        conn.execute(
            """
            INSERT INTO node_key_events (event_id, node_id, old_key_id, new_key_id, effective_at_ms, grace_until_ms)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (event_id, node_id, old_key_id, new_key_id, effective_at_ms, grace_until_ms),
        )
        conn.execute(
            """
            INSERT INTO node_replay_state (node_id, last_accepted_seq, active_key_id, grace_key_id, grace_until_ms, updated_at_ms)
            VALUES (?, -1, ?, ?, ?, ?)
            ON CONFLICT(node_id) DO UPDATE SET
                active_key_id = excluded.active_key_id,
                grace_key_id = excluded.grace_key_id,
                grace_until_ms = excluded.grace_until_ms,
                updated_at_ms = excluded.updated_at_ms
            """,
            (node_id, new_key_id, old_key_id, grace_until_ms, effective_at_ms),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def ingest_signed_frame(
    conn: sqlite3.Connection,
    *,
    frame: bytes,
    node_id: str,
    keyring: dict[int, KeyRecord],
    now_ms: int,
) -> tuple[str, str | None]:
    try:
        meta = unpack_frame(frame, keyring=keyring, require_signed=True)
    except CodecSecurityError as exc:
        code = str(exc) if str(exc).startswith("ERR_") else "ERR_INVALID_SIGNATURE"
        quarantine_frame(conn, frame.hex(), "lora_sms", now_ms, code, str(exc))
        return "quarantined", code
    except ValueError as exc:
        code = str(exc) if str(exc).startswith("ERR_") else "ERR_SCHEMA_MISMATCH"
        quarantine_frame(conn, frame.hex(), "lora_sms", now_ms, code, str(exc))
        return "quarantined", code

    key_id = int(meta["key_id"])
    seq_no = int(meta["seq_no"])

    conn.isolation_level = None
    conn.execute("BEGIN IMMEDIATE")
    try:
        state = conn.execute(
            """
            SELECT last_accepted_seq, active_key_id, grace_key_id, grace_until_ms
            FROM node_replay_state WHERE node_id = ?
            """,
            (node_id,),
        ).fetchone()

        if state is None:
            last_seq, active_kid, grace_kid, grace_until = -1, key_id, None, None
            conn.execute(
                """
                INSERT INTO node_replay_state (node_id, last_accepted_seq, active_key_id, updated_at_ms)
                VALUES (?, -1, ?, ?)
                """,
                (node_id, key_id, now_ms),
            )
        else:
            last_seq, active_kid, grace_kid, grace_until = state

        key_allowed = (key_id == active_kid) or (
            grace_kid is not None and grace_until is not None and key_id == grace_kid and now_ms <= grace_until
        )
        if not key_allowed:
            conn.execute("COMMIT")
            quarantine_frame(conn, frame.hex(), "lora_sms", now_ms, "ERR_STALE_KEY_ID", f"key_id={key_id} active={active_kid}")
            return "quarantined", "ERR_STALE_KEY_ID"

        if seq_no <= last_seq:
            conn.execute("COMMIT")
            quarantine_frame(conn, frame.hex(), "lora_sms", now_ms, "ERR_REPLAY_SEQ", f"seq={seq_no} <= last={last_seq}")
            return "replay_rejected", "ERR_REPLAY_SEQ"

        conn.execute(
            """
            UPDATE node_replay_state
            SET last_accepted_seq = ?, updated_at_ms = ?
            WHERE node_id = ?
            """,
            (seq_no, now_ms, node_id),
        )
        conn.execute("COMMIT")
        return "accepted", None
    except Exception:
        conn.execute("ROLLBACK")
        raise
