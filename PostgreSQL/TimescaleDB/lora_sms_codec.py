# lora_sms_codec.py
import struct
import zlib

MAGIC = 0x4146
HEADER_FMT = "!HBBBIIBfI"  # 2+1+1+1+4+4+4+1+4+4 = 26 bytes
HEADER_SIZE = struct.calcsize(HEADER_FMT)
MAX_FRAG_BYTES = 128  # safe inside SMS 140B binary & LoRa SF7-SF10 payloads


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
) -> bytes:
    if len(payload) > MAX_FRAG_BYTES:
        raise ValueError(f"payload exceeds {MAX_FRAG_BYTES} bytes")
    ver_flags = (1 << 4) | (flags & 0x0F)
    draft = struct.pack(
        HEADER_FMT, MAGIC, ver_flags, frag_idx, frag_cnt, node_hash32, seq_no, epoch_s, metric_id, value, 0
    ) + payload
    crc = zlib.crc32(draft) & 0xFFFFFFFF
    return struct.pack(
        HEADER_FMT, MAGIC, ver_flags, frag_idx, frag_cnt, node_hash32, seq_no, epoch_s, metric_id, value, crc
    ) + payload


def unpack_frame(frame: bytes) -> dict:
    if len(frame) < HEADER_SIZE:
        raise ValueError("ERR_TRUNCATED_FRAME")
    magic, ver_flags, frag_idx, frag_cnt, node_hash32, seq_no, epoch_s, metric_id, value, crc = struct.unpack_from(
        HEADER_FMT, frame, 0
    )
    if magic != MAGIC or (ver_flags >> 4) != 1:
        raise ValueError("ERR_SCHEMA_MISMATCH")
    zeroed = struct.pack(
        HEADER_FMT, magic, ver_flags, frag_idx, frag_cnt, node_hash32, seq_no, epoch_s, metric_id, value, 0
    ) + frame[HEADER_SIZE:]
    if (zlib.crc32(zeroed) & 0xFFFFFFFF) != crc:
        raise ValueError("ERR_CRC_MISMATCH")
    return {
        "flags": ver_flags & 0x0F,
        "frag_idx": frag_idx,
        "frag_cnt": frag_cnt,
        "node_hash32": node_hash32,
        "seq_no": seq_no,
        "epoch_s": epoch_s,
        "metric_id": metric_id,
        "value": value,
        "payload": frame[HEADER_SIZE:],
    }


def fragment_blob(blob: bytes, chunk_size: int = 96) -> list[bytes]:
    if not blob:
        return [b""]
    return [blob[i : i + chunk_size] for i in range(0, len(blob), chunk_size)]
