# lora_sms_codec.py
from __future__ import annotations

import hashlib
import struct
import zlib
from dataclasses import dataclass

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

MAGIC = 0x4146
HEADER_FMT = "!HBBBIIBfI"  # 26 bytes
HEADER_SIZE = struct.calcsize(HEADER_FMT)
MAX_FRAG_BYTES = 128

FLAG_SIGNED = 0x08
TRAILER_FMT = "!H64s"  # key_id (u16), ed25519_sig (64B)
TRAILER_SIZE = struct.calcsize(TRAILER_FMT)


class CodecSecurityError(ValueError):
    """Raised on signature failure, key mismatch, or replay violation."""


@dataclass(frozen=True)
class KeyRecord:
    key_id: int
    public_key: Ed25519PublicKey
    valid_from_s: int
    valid_until_s: int | None = None  # None = no upper bound; grace overlap supported

    def is_active_at(self, epoch_s: int) -> bool:
        if epoch_s < self.valid_from_s:
            return False
        if self.valid_until_s is not None and epoch_s > self.valid_until_s:
            return False
        return True


def _signing_digest(header_no_crc: bytes, payload: bytes, key_id: int) -> bytes:
    h = hashlib.sha256()
    h.update(b"aura.smart-farming.frame.v1\x00")
    h.update(struct.pack("!H", key_id))
    h.update(header_no_crc)
    h.update(payload)
    return h.digest()


def pack_frame(
    *,
    node_hash32: int,
    seq_no: int,
    epoch_s: int,
    metric_id: int,
    value: float,
    flags: int = 0,
    frag_idx: int = 0,
    frag_cnt: int = 1,
    payload: bytes = b"",
    signing_key: tuple[int, Ed25519PrivateKey] | None = None,
) -> bytes:
    if len(payload) > MAX_FRAG_BYTES:
        raise ValueError(f"payload exceeds {MAX_FRAG_BYTES} bytes")
    is_signed = signing_key is not None
    effective_flags = (flags & 0x07) | (FLAG_SIGNED if is_signed else 0)
    ver_flags = (1 << 4) | effective_flags

    draft = struct.pack(
        HEADER_FMT, MAGIC, ver_flags, frag_idx, frag_cnt, node_hash32, seq_no, epoch_s, metric_id, value, 0
    ) + payload
    crc = zlib.crc32(draft) & 0xFFFFFFFF
    header_crc = struct.pack(
        HEADER_FMT, MAGIC, ver_flags, frag_idx, frag_cnt, node_hash32, seq_no, epoch_s, metric_id, value, crc
    )
    frame = header_crc + payload

    if signing_key is None:
        return frame

    key_id, priv = signing_key
    header_zero_crc = struct.pack(
        HEADER_FMT, MAGIC, ver_flags, frag_idx, frag_cnt, node_hash32, seq_no, epoch_s, metric_id, value, 0
    )
    sig = priv.sign(_signing_digest(header_zero_crc, payload, key_id))
    return frame + struct.pack(TRAILER_FMT, key_id, sig)


def unpack_frame(
    frame: bytes,
    *,
    keyring: dict[int, KeyRecord] | None = None,
    require_signed: bool = False,
) -> dict:
    if len(frame) < HEADER_SIZE:
        raise ValueError("ERR_TRUNCATED_FRAME")

    magic, ver_flags, frag_idx, frag_cnt, node_hash32, seq_no, epoch_s, metric_id, value, crc = struct.unpack_from(
        HEADER_FMT, frame, 0
    )
    if magic != MAGIC or (ver_flags >> 4) != 1:
        raise ValueError("ERR_SCHEMA_MISMATCH")

    flags = ver_flags & 0x0F
    is_signed = bool(flags & FLAG_SIGNED)
    if require_signed and not is_signed:
        raise CodecSecurityError("ERR_UNSIGNED_FRAME")

    key_id: int | None = None
    if is_signed:
        if len(frame) < HEADER_SIZE + TRAILER_SIZE:
            raise ValueError("ERR_TRUNCATED_SIGNATURE")
        trailer_offset = len(frame) - TRAILER_SIZE
        key_id, sig = struct.unpack_from(TRAILER_FMT, frame, trailer_offset)
        body_end = trailer_offset
    else:
        sig = b""
        body_end = len(frame)

    payload = frame[HEADER_SIZE:body_end]
    header_zero_crc = struct.pack(
        HEADER_FMT, MAGIC, ver_flags, frag_idx, frag_cnt, node_hash32, seq_no, epoch_s, metric_id, value, 0
    )
    if (zlib.crc32(header_zero_crc + payload) & 0xFFFFFFFF) != crc:
        raise ValueError("ERR_CRC_MISMATCH")

    if is_signed:
        if not keyring or key_id not in keyring:
            raise CodecSecurityError("ERR_UNKNOWN_KEY_ID")
        rec = keyring[key_id]
        if not rec.is_active_at(epoch_s):
            raise CodecSecurityError("ERR_KEY_WINDOW_INVALID")
        try:
            rec.public_key.verify(sig, _signing_digest(header_zero_crc, payload, key_id))
        except Exception as exc:
            raise CodecSecurityError("ERR_INVALID_SIGNATURE") from exc

    return {
        "flags": flags,
        "signed": is_signed,
        "key_id": key_id,
        "frag_idx": frag_idx,
        "frag_cnt": frag_cnt,
        "node_hash32": node_hash32,
        "seq_no": seq_no,
        "epoch_s": epoch_s,
        "metric_id": metric_id,
        "value": value,
        "payload": payload,
    }


def fragment_blob(blob: bytes, chunk_size: int = 96) -> list[bytes]:
    if not blob:
        return [b""]
    return [blob[i : i + chunk_size] for i in range(0, len(blob), chunk_size)]
