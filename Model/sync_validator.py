# Replay window helper & ingest_signed_frame replacement for sync_validator.py
REPLAY_WINDOW_BITS = 64
REPLAY_WINDOW_MASK = (1 << REPLAY_WINDOW_BITS) - 1


def init_replay_window_migration(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS node_replay_state (
            node_id TEXT PRIMARY KEY,
            last_accepted_seq INTEGER NOT NULL DEFAULT -1,
            max_seen_seq INTEGER NOT NULL DEFAULT -1,
            replay_bitmap INTEGER NOT NULL DEFAULT 0,
            active_key_id INTEGER NOT NULL,
            grace_key_id INTEGER,
            grace_until_ms INTEGER,
            updated_at_ms INTEGER NOT NULL
        );
        """
    )
    cols = {r[1] for r in conn.execute("PRAGMA table_info(node_replay_state)").fetchall()}
    if "max_seen_seq" not in cols:
        conn.execute("ALTER TABLE node_replay_state ADD COLUMN max_seen_seq INTEGER NOT NULL DEFAULT -1")
    if "replay_bitmap" not in cols:
        conn.execute("ALTER TABLE node_replay_state ADD COLUMN replay_bitmap INTEGER NOT NULL DEFAULT 0")


def _eval_replay_window(max_seen_seq: int, bitmap: int, seq_no: int) -> tuple[bool, int, int, str | None]:
    if seq_no < 0:
        return False, max_seen_seq, bitmap, "ERR_INVALID_SEQ"

    bitmap &= REPLAY_WINDOW_MASK

    if max_seen_seq < 0:
        return True, seq_no, 0, None

    if seq_no > max_seen_seq:
        delta = seq_no - max_seen_seq
        if delta >= REPLAY_WINDOW_BITS:
            shifted = 1 << (REPLAY_WINDOW_BITS - 1)
        else:
            shifted = ((bitmap << delta) | (1 << (delta - 1))) & REPLAY_WINDOW_MASK
        return True, seq_no, shifted, None

    lag = max_seen_seq - seq_no
    if lag == 0 or lag >= REPLAY_WINDOW_BITS:
        return False, max_seen_seq, bitmap, "ERR_REPLAY_SEQ"

    bit_mask = 1 << (lag - 1)
    if bitmap & bit_mask:
        return False, max_seen_seq, bitmap, "ERR_REPLAY_SEQ"

    return True, max_seen_seq, (bitmap | bit_mask) & REPLAY_WINDOW_MASK, None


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
            SELECT last_accepted_seq, max_seen_seq, replay_bitmap, active_key_id, grace_key_id, grace_until_ms
            FROM node_replay_state WHERE node_id = ?
            """,
            (node_id,),
        ).fetchone()

        if state is None:
            last_seq, max_seen, bitmap, active_kid, grace_kid, grace_until = -1, -1, 0, key_id, None, None
            conn.execute(
                """
                INSERT INTO node_replay_state (
                    node_id, last_accepted_seq, max_seen_seq, replay_bitmap, active_key_id, updated_at_ms
                ) VALUES (?, -1, -1, 0, ?, ?)
                """,
                (node_id, key_id, now_ms),
            )
        else:
            last_seq, max_seen, bitmap, active_kid, grace_kid, grace_until = state

        key_allowed = (key_id == active_kid) or (
            grace_kid is not None and grace_until is not None and key_id == grace_kid and now_ms <= grace_until
        )
        if not key_allowed:
            conn.execute("COMMIT")
            quarantine_frame(conn, frame.hex(), "lora_sms", now_ms, "ERR_STALE_KEY_ID", f"key_id={key_id} active={active_kid}")
            return "quarantined", "ERR_STALE_KEY_ID"

        allowed, next_max_seen, next_bitmap, err_code = _eval_replay_window(max_seen, bitmap, seq_no)
        if not allowed:
            conn.execute("COMMIT")
            quarantine_frame(
                conn,
                frame.hex(),
                "lora_sms",
                now_ms,
                err_code or "ERR_REPLAY_SEQ",
                f"seq={seq_no} max_seen={max_seen}",
            )
            return "replay_rejected", err_code or "ERR_REPLAY_SEQ"

        next_last_accepted = max(last_seq, seq_no)
        conn.execute(
            """
            UPDATE node_replay_state
            SET last_accepted_seq = ?, max_seen_seq = ?, replay_bitmap = ?, updated_at_ms = ?
            WHERE node_id = ?
            """,
            (next_last_accepted, next_max_seen, next_bitmap, now_ms, node_id),
        )
        conn.execute("COMMIT")
        return "accepted", None
    except Exception:
        conn.execute("ROLLBACK")
        raise
