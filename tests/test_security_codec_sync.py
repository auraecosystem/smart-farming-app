# test_security_codec_sync.py
import sqlite3
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from lora_sms_codec import CodecSecurityError, KeyRecord, pack_frame, unpack_frame
from sync_validator import SyncInvariantError, init_db, init_security_tables, ingest_signed_frame, rotate_node_key


def _gen_key(key_id: int, valid_from_s: int = 0, valid_until_s: int | None = None):
    priv = Ed25519PrivateKey.generate()
    rec = KeyRecord(key_id=key_id, public_key=priv.public_key(), valid_from_s=valid_from_s, valid_until_s=valid_until_s)
    return priv, rec


def test_ed25519_sign_verify_and_tamper_detection():
    priv1, rec1 = _gen_key(1, valid_from_s=1_700_000_000)
    keyring = {1: rec1}

    frame = pack_frame(
        node_hash32=0xA101,
        seq_no=1,
        epoch_s=1_766_808_000,
        metric_id=1,
        value=31.5,
        payload=b"ok",
        signing_key=(1, priv1),
    )
    meta = unpack_frame(frame, keyring=keyring, require_signed=True)
    assert meta["signed"] is True
    assert meta["key_id"] == 1

    tampered = bytearray(frame)
    tampered[12] ^= 0x01
    with pytest.raises(ValueError, match="ERR_CRC_MISMATCH"):
        unpack_frame(bytes(tampered), keyring=keyring, require_signed=True)


def test_anti_replay_and_key_rotation_grace_window():
    conn = sqlite3.connect(":memory:")
    init_db(conn)
    init_security_tables(conn)

    priv1, rec1 = _gen_key(1, valid_from_s=1_700_000_000, valid_until_s=1_800_000_000)
    priv2, rec2 = _gen_key(2, valid_from_s=1_766_800_000, valid_until_s=None)
    keyring = {1: rec1, 2: rec2}

    t0_ms = 1_766_808_000_000
    f1 = pack_frame(node_hash32=0xA101, seq_no=10, epoch_s=t0_ms // 1000, metric_id=1, value=29.0, signing_key=(1, priv1))
    assert ingest_signed_frame(conn, frame=f1, node_id="node-a101", keyring=keyring, now_ms=t0_ms) == ("accepted", None)

    # Replay same seq_no must be rejected.
    assert ingest_signed_frame(conn, frame=f1, node_id="node-a101", keyring=keyring, now_ms=t0_ms + 1000) == (
        "replay_rejected",
        "ERR_REPLAY_SEQ",
    )

    # Rotate key 1 -> 2 with 60s grace window.
    rot_ms = t0_ms + 10_000
    rotate_node_key(
        conn,
        event_id="rot-01",
        node_id="node-a101",
        old_key_id=1,
        new_key_id=2,
        effective_at_ms=rot_ms,
        grace_ms=60_000,
    )

    # Old key still accepted during grace window if seq_no advances.
    f2_old = pack_frame(
        node_hash32=0xA101, seq_no=11, epoch_s=(rot_ms + 20_000) // 1000, metric_id=1, value=29.4, signing_key=(1, priv1)
    )
    assert ingest_signed_frame(conn, frame=f2_old, node_id="node-a101", keyring=keyring, now_ms=rot_ms + 20_000) == (
        "accepted",
        None,
    )

    # New key accepted after rotation.
    f3_new = pack_frame(
        node_hash32=0xA101, seq_no=12, epoch_s=(rot_ms + 30_000) // 1000, metric_id=1, value=29.8, signing_key=(2, priv2)
    )
    assert ingest_signed_frame(conn, frame=f3_new, node_id="node-a101", keyring=keyring, now_ms=rot_ms + 30_000) == (
        "accepted",
        None,
    )

    # After grace expires, old key is quarantined even with monotonic seq_no.
    after_grace_ms = rot_ms + 120_000
    f4_expired_key = pack_frame(
        node_hash32=0xA101, seq_no=13, epoch_s=after_grace_ms // 1000, metric_id=1, value=30.0, signing_key=(1, priv1)
    )
    assert ingest_signed_frame(conn, frame=f4_expired_key, node_id="node-a101", keyring=keyring, now_ms=after_grace_ms) == (
        "quarantined",
        "ERR_STALE_KEY_ID",
    )

    # Mismatched old_key_id on second rotation fails closed.
    with pytest.raises(SyncInvariantError):
        rotate_node_key(
            conn,
            event_id="rot-02",
            node_id="node-a101",
            old_key_id=99,
            new_key_id=3,
            effective_at_ms=after_grace_ms,
        )
